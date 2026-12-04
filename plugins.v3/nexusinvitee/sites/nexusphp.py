"""
标准NexusPHP站点处理
"""
import re
from typing import Dict, Any
from urllib.parse import parse_qs, urljoin, urlsplit
import requests
from bs4 import BeautifulSoup
try:
    from app.sdk.logging import logger
except ImportError:
    from app.log import logger


from .reference.nexusphp import NexusPhpHandler as _ReferenceHandler
from .merge_support import RecordingSession, apply_nexus_policies, merge_result
from ..parsing import sanitize_invitees
from ..invite_metadata import account_bonus_fields, column_name, compact_invite_result, invite_refusal, member_email, member_level, rank_palette, shop_bonus_fields
from ..site_access import COOKIE_EXPIRED_REASON, TWO_FACTOR_REQUIRED_REASON, challenge_info, classify, failure
from ..site_profile import DYNAMIC_REASON, inspect_html, inspect_response


def _member_key(member):
    """A profile ID survives badges/formatting; an invitation link is not a profile."""
    profile = urlsplit(str(member.get("profile_url") or ""))
    if profile.path.rsplit("/", 1)[-1].lower() == "userdetails.php":
        uid = parse_qs(profile.query).get("id", [""])[0]
        if uid.isdigit():
            return "id", uid
    return "name", str(member.get("username") or "").strip()


def _scoped_members(reference, parsed):
    """Keep useful reference-only fields only for rows present in the real table."""
    by_key = {_member_key(row): row for row in (reference or []) if isinstance(row, dict)}
    by_name = {str(row.get("username") or "").strip(): row for row in (reference or []) if isinstance(row, dict)}
    result = []
    for member in parsed:
        key = _member_key(member)
        extra = by_key.get(key)
        if extra is None:
            same_name = by_name.get(member["username"])
            if same_name and (key[0] == "name" or _member_key(same_name)[0] == "name"):
                extra = same_name
        row = dict(extra or {})
        row.update(member)
        result.append(row)
    return sanitize_invitees(result)


def _has_disabled_icon(username_cell):
    """Only inspect actual icons in the username cell, not disabled controls."""
    labels = {'disabled', '禁用', '已禁用', '被禁用', '封禁', '已封禁'}
    for image in username_cell.find_all('img'):
        if 'disabled' in {str(value).casefold() for value in image.get('class', [])}:
            return True
        if any(str(image.get(attr, '')).strip().casefold() in labels for attr in ('alt', 'title')):
            return True
        try:
            filename = urlsplit(str(image.get('src', ''))).path.rsplit('/', 1)[-1].casefold()
        except ValueError:
            continue
        if filename in {'disabled.gif', 'disabled.png', 'disabled.svg', 'disabled.webp'}:
            return True
    return False


class NexusPhpHandler(_ReferenceHandler):
    site_schema = "nexusphp"

    RANK_ORDER = [
        "banned", "peasant", "user", "poweruser", "eliteuser", "crazyuser", 
        "insaneuser", "veteranuser", "extremeuser", "ultimateuser", "nexusmaster", 
        "vip", "retiree", "uploader", "moderator", "administrator", "sysop", "staffleader"
    ]

    def _get_rank_index(self, rank_name: str) -> int:
        """
        获取等级权重索引，用于比较等级高低
        """
        if not rank_name:
            return -1
        # 清理名称: 去除空格，转小写，去除 _name 后缀
        clean_name = rank_name.lower().replace(" ", "").replace("_name", "")
        
        # 1. 优先尝试正则提取标准等级单词
        # 倒序匹配，优先匹配长词
        for r in reversed(self.RANK_ORDER):
            if r in clean_name:
                return self.RANK_ORDER.index(r)
        
        # 2. 尝试提取纯英文字母再次匹配
        en_match = re.search(r'([a-z]+)', clean_name)
        if en_match:
            candidate = en_match.group(1)
            if candidate in self.RANK_ORDER:
                return self.RANK_ORDER.index(candidate)
        
        return 0 # 无法识别时默认为 User 级别

    def _get_user_id(self, session: requests.Session, site_url: str) -> str:
        """
        获取用户ID (健壮版)
        """
        # 1. 尝试访问首页获取Cookie中的信息或跳转
        index_url = urljoin(site_url, "index.php")
        try:
            response = session.home_response if isinstance(session, RecordingSession) else None
            if response is None:
                response = session.get(index_url, timeout=(10, 20), allow_redirects=True)
        except requests.RequestException as e:
            logger.error(f"访问首页失败: {e}")
            return None

        if response.status_code != 200:
            logger.error(f"访问首页返回错误代码: {response.status_code}")
            return None

        html_content = response.text
        
        # 简单检查登录状态
        if "login.php" in response.url or "需要登录" in html_content:
            logger.error("未登录或Cookie已失效")
            return None

        soup = BeautifulSoup(html_content, 'html.parser')
        
        # 策略 A: 查找 invite.php?id= 链接
        invite_link = soup.select_one('a[href*="invite.php?id="]')
        if invite_link:
            match = re.search(r'[?&]id=(\d+)', invite_link['href'])
            if match: return match.group(1)

        # 策略 B: 查找 userdetails.php?id= 链接
        user_link = soup.select_one('a[href*="userdetails.php?id="]')
        if user_link:
            match = re.search(r'[?&]id=(\d+)', user_link['href'])
            if match: return match.group(1)
        
        # 策略 C: 查找 usercp.php?uid= 链接
        uid_link = soup.select_one('a[href*="usercp.php?uid="]')
        if uid_link:
            match = re.search(r'[?&]uid=(\d+)', uid_link['href'])
            if match: return match.group(1)

        # 策略 D: 全文正则兜底
        match = re.search(r'invite\.php\?id=(\d+)', html_content)
        if match: return match.group(1)
        
        match = re.search(r'userdetails\.php\?id=(\d+)', html_content)
        if match: return match.group(1)

        return None

    def _extract_current_user_rank(self, soup: BeautifulSoup, user_id: str) -> str:
        """
        从页面提取当前用户的等级名称
        """
        try:
            # 1. 查找所有指向当前用户的链接 (遍历防止命中无Class的链接)
            links = soup.select(f'a[href*="userdetails.php?id={user_id}"]')
            for link in links:
                classes = link.get('class', [])
                for cls in classes:
                    # 优先匹配带有 _Name 的 Class (如 UltimateUser_Name)
                    if '_Name' in cls:
                        return cls.replace('_Name', '')
                    # 其次匹配标准等级名称
                    if cls.lower() in self.RANK_ORDER:
                        return cls
            
            # 2. 尝试找顶部信息栏的等级文本
            info_block = soup.select_one('#info_block')
            if info_block:
                text = info_block.get_text()
                match = re.search(r'(?:等级|Class)\s*(?:\[.*?\])?\s*[:：]\s*([a-zA-Z\s]+)', text)
                if match:
                    return match.group(1).strip()
        except:
            pass
        return ""

    def _validate_nexusphp_structure(self, soup: BeautifulSoup, site_url="") -> bool:
        """
        验证页面是否具有 NexusPHP 结构特征
        """
        return inspect_html(str(soup), site_url)["schema"] == "nexusphp"

    def _local_parse_nexusphp_invite_page(self, site_name: str, html_content: str, is_next_page: bool = False, *, soup=None) -> Dict[str, Any]:
        """
        解析NexusPHP邀请页面HTML内容 (通用逻辑)
        """
        result = {
            "invite_status": {
                "can_invite": False,
                "reason": "",
                "permanent_count": 0,
                "temporary_count": 0
            },
            "invitees": []
        }
        
        if not is_next_page and inspect_html(html_content)["schema"] != "nexusphp":
            result["error"] = "非NexusPHP站点 (结构不匹配)"
            result["invite_status"]["reason"] = result["error"]
            return result
        if soup is None:
            soup = BeautifulSoup(html_content, 'html.parser')
        
        page_text = soup.get_text()

        # 1. 解析邀请状态
        if not is_next_page:
            # 顶部栏数量
            info_block = soup.select_one('#info_block')
            if info_block:
                invite_link = info_block.select_one('a[href*="invite.php"]')
                if invite_link:
                    parent_text = info_block.get_text(" ", strip=True)
                    match = re.search(r'(?:邀请|邀請|探视权?|探視權?|查看权|查看權|invites?)\s*(?:\[\s*[^\]]{0,20}\]|发送|發送|send|查看|view)?\s*[:：]?\s*([\d,]+)(?:\s*[(（]\s*([\d,]+)\s*[)）])?', parent_text, re.IGNORECASE)
                    if match:
                        result['_invite_count_found'] = True
                        result["invite_status"]["permanent_count"] = int(match.group(1).replace(',', ''))
                        if match.group(2):
                            result["invite_status"]["temporary_count"] = int(match.group(2).replace(',', ''))
                bonus = re.search(r'(?:魔力(?:值)?|积分|bonus|credits)\s*(?:\[[^\]]{0,20}\])?\s*[:：]\s*([\d,]+(?:\.\d+)?)', info_block.get_text(" ", strip=True), re.IGNORECASE)
                if bonus:
                    result["invite_status"]["bonus"] = float(bonus.group(1).replace(',', ''))
            
            # 剩余邀请文本
            rem_match = re.search(r'[(（]\s*(\d+)\s*个?剩余邀请\s*[)）]', page_text)
            if rem_match:
                count = int(rem_match.group(1))
                if count > 0 and result["invite_status"]["permanent_count"] == 0:
                    result["invite_status"]["temporary_count"] = count

            if result["invite_status"]["permanent_count"] == 0 and result["invite_status"]["temporary_count"] == 0:
                for li in soup.select('ul > li'):
                    txt = li.get_text(strip=True)
                    if '邀请名额' in txt:
                        m = re.search(r'[:：]\s*(\d+)', txt)
                        if m:
                            c = int(m.group(1))
                            if '临时' in txt: result["invite_status"]["temporary_count"] = c
                            else: result["invite_status"]["permanent_count"] = c

            if result["invite_status"]["permanent_count"] > 0 or result["invite_status"]["temporary_count"] > 0:
                result["invite_status"]["can_invite"] = True
                result["invite_status"]["reason"] = f"永久={result['invite_status']['permanent_count']}, 临时={result['invite_status']['temporary_count']}"

            # 检查表单和错误提示
            can_invite = False
            invite_reason = ""
            
            invite_forms = soup.select('form[action*="takeinvite.php"], form[action*="invite.php"][action*="new"]')
            if invite_forms:
                for form in invite_forms:
                    if form.select_one('input[type="submit"]:not([disabled])'):
                        can_invite = True
                        invite_reason = "存在可用邀请表单"
                        break
            
            if not can_invite:
                disabled_btn = soup.select_one('input[type="submit"][disabled]')
                if disabled_btn:
                    val = disabled_btn.get('value', '').strip()
                    if val and len(val) > 1 and "disabled" not in val.lower() and "submit" not in val.lower():
                        invite_reason = val

                if not invite_reason:
                    p_error = soup.select_one('p[align="center"][style*="color:red"], font[color="red"]')
                    if p_error:
                        t = p_error.get_text(strip=True)
                        if "无法" in t or "权限" in t or "关闭" in t or "没有可用" in t:
                            invite_reason = t

                if not invite_reason:
                    td_errors = soup.select('td[colspan][style*="color:red"]')
                    for td in td_errors:
                        t = td.get_text(strip=True)
                        if len(t) < 100 and "copyright" not in t.lower() and "powered by" not in t.lower():
                            invite_reason = t
                            break

                if not invite_reason:
                    full_sentence_patterns = [
                        r"(只有[^。]*?邀请其他人加入[^。]*)", 
                        r"(只有[^。]*?才能发送邀请[^。]*)",
                        r"([^。]*及以上[^。]*才能发送邀请)",
                        r"(当前账户上限数已到[^。]*)",
                        r"(没有邀请权限[^。]*)",
                        r"(邀请系统已关闭[^。]*)"
                    ]
                    for p in full_sentence_patterns:
                        m = re.search(p, page_text)
                        if m:
                            invite_reason = m.group(1).strip()
                            break

            if can_invite:
                result["invite_status"]["can_invite"] = True
                if not result["invite_status"]["reason"]:
                    result["invite_status"]["reason"] = invite_reason or "可以发送邀请"
            elif invite_reason:
                result["invite_status"]["can_invite"] = False
                result["invite_status"]["reason"] = invite_reason

        invitees = self._parse_member_table(soup)
        if invitees is not None:
            result["_member_table_found"] = True
            result["invitees"] = invitees
        return result

    @staticmethod
    def _parse_member_table(soup):
        """Return the recognized member list, or None when the table is absent."""
        tables = soup.find_all('table')
        palette = rank_palette(soup)
        
        for table in tables:
            headers = []
            header_row = None
            rows = [row for row in table.find_all('tr') if row.find_parent('table') is table]
            start_idx = 0
            
            for i, row in enumerate(rows):
                cells = row.find_all(['td', 'th'], recursive=False)
                if len(cells) < 2:
                    continue
                candidate = [column_name(c.get_text()) for c in cells]
                # Only recall lists use this combination for a registered invitee.
                if {'邀请码', '邀请人邮箱', '回收邀请'}.issubset(candidate):
                    aliases = {'邀请人': '用户名', '邀请人邮箱': '邮箱'}
                    candidate = [aliases.get(text, text) for text in candidate]
                has_user = any(text in {'用户名', '用戶名', 'username', 'user', '名字'} for text in candidate)
                has_data = any(any(key in text for key in ('上传', 'upload', '邮箱', '邮件', 'email', '分享率', 'ratio')) for text in candidate)
                if has_user and has_data:
                    header_row = row
                    headers = candidate
                    start_idx = i + 1
                    break
            
            if not header_row: continue
            invitees = []
            has_activation_column = any(header in {'启用', '啟用', 'enabled'} for header in headers)

            for row in rows[start_idx:]:
                cells = row.find_all(['td', 'th'], recursive=False)
                if any(cell.name == 'th' or 'colhead' in cell.get('class', []) for cell in cells): continue
                if len(cells) < len(headers) or len(cells) < 2: continue
                
                invitee = {}
                classes = row.get('class', [])
                is_banned = False if has_activation_column else (any(c in ['rowbanned', 'banned', 'disabled'] for c in classes) or row.select_one('.disabled'))
                activation_enabled = None
                disabled_icon = False
                
                valid = False
                username_cell = None
                for i, cell in enumerate(cells):
                    if i >= len(headers): break
                    h = headers[i]
                    txt = cell.get_text(strip=True)
                    
                    if h in {'用户名', '用戶名', 'username', 'user', '名字'}:
                        username_cell = cell
                        if txt in ['用户名', 'Username']: 
                            valid = False; break
                        a = cell.select_one('a[href*="userdetails.php"]') or cell.select_one('a')
                        disabled_icon = _has_disabled_icon(cell)
                        if not has_activation_column and disabled_icon:
                            is_banned = True
                        if a:
                            invitee["username"] = a.get_text(strip=True)
                            invitee["profile_url"] = a.get('href', '')
                            
                        else:
                            invitee["username"] = txt
                        if invitee["username"]: valid = True
                    
                    elif '等级' in h or 'class' in h or 'level' in h: 
                        if txt and txt not in {'-', '--', '未知'}:
                            invitee["level"] = txt
                    
                    elif any(word in h for word in ('邮箱', '邮件', 'mail')): invitee["email"] = member_email(cell)
                    elif h in {'启用', '啟用', 'enabled'}:
                        if txt.casefold() in {'no', 'false', '0', '否', '未启用', '未啟用'}:
                            activation_enabled = False
                        elif txt.casefold() in {'yes', 'true', '1', '是', '已启用', '已啟用'}:
                            activation_enabled = True
                    elif any(word in h for word in ('狀態', '状态', 'status')):
                        invitee['status'] = txt
                        marks = " ".join(str(img.get(attr, '')) for img in cell.find_all('img') for attr in ('alt', 'title', 'src'))
                        if re.search(r'\b(?:no|disabled|banned)\b|禁用|封禁|已禁|被禁', txt + ' ' + marks, re.IGNORECASE):
                            is_banned = True
                    elif ('upload' in h or '上传' in h) and ('count' in h or '数' in h):
                        invitee['uploaded_count'] = txt
                        invitee.setdefault('uploaded', '')
                    elif '上传' in h or 'upload' in h: invitee["uploaded"] = txt
                    elif '下载' in h or 'download' in h: invitee["downloaded"] = txt
                    elif '率' in h or 'ratio' in h:
                        invitee["ratio"] = txt
                        try:
                            clean = txt.replace(',', '').replace('Inf.', '∞')
                            invitee["ratio_value"] = 1e20 if '∞' in clean or 'inf' in clean.lower() else float(clean)
                        except: invitee["ratio_value"] = 0
                    elif h in {'lastannouncetime', 'lastseedreport'} or '汇报' in h or '做种报告' in h:
                        invitee['last_seed_report'] = txt
                        invitee.setdefault('last_seen', txt)
                    elif '注册' in h or '加入' in h or 'join' in h or h in {'added', 'dateadded', 'registrationdate'}: invitee["join_date"] = txt
                    elif '访' in h or 'seen' in h or '动' in h: invitee["last_seen"] = txt
                    elif ('做种' in h and '数' in h) or h in {'seedingcount', 'seedingcounts', 'seeding'}: invitee["seeding"] = txt
                    elif '体' in h or 'size' in h: invitee["seeding_size"] = txt
                    elif h in {'seedingbonusperhour', 'seedbonusperhour'} or '做种时魔' in h:
                        invitee['seed_magic'] = txt
                    elif h == 'haremaddition' or '加成' in h or '魔' in h or '分' in h or 'bonus' in h: invitee["seed_bonus"] = txt
                
                if valid:
                    if not invitee.get('level') and username_cell is not None:
                        invitee['level'] = member_level(username_cell, palette)
                    if has_activation_column:
                        # NexusPHP's enabled=no is not, by itself, a ban.
                        # Keep confirmation status separate from activation.
                        invitee['disabled_icon'] = bool(disabled_icon)
                        invitee['enabled'] = 'No' if disabled_icon or activation_enabled is False else 'Yes'
                        is_banned = disabled_icon
                    else:
                        invitee["enabled"] = "No" if is_banned else "Yes"
                    if not invitee.get('status'):
                        invitee['status'] = '已禁用' if is_banned else '未启用' if activation_enabled is False else '已确认'
                    rv = invitee.get("ratio_value", 0)
                    if rv >= 1e20: invitee["ratio_health"] = "excellent"
                    elif rv >= 1.0: invitee["ratio_health"] = "good"
                    elif rv >= 0.5: invitee["ratio_health"] = "warning"
                    elif rv > 0: invitee["ratio_health"] = "danger"
                    else: invitee["ratio_health"] = "neutral" 
                    invitees.append(invitee)
            
            # A recognized empty member table is also authoritative. Do not
            # fall through to a surrounding layout or sent-invitation table.
            return invitees
        return None

    def _local_parse_bonus_shop(self, site_name: str, html_content: str) -> Dict[str, Any]:
        """
        解析魔力值商店页面
        """
        result = {
            "bonus": 0,
            "permanent_invite_price": 0,
            "temporary_invite_price": 0,
            "purchase_refusal_reason": "",
            "min_class_required": None
        }
        
        try:
            soup = BeautifulSoup(html_content, 'html.parser')
            fields = shop_bonus_fields(soup)
            result.update(fields)
            result["bonus_complete"] = bool(fields)

            # 2. 获取价格
            tables = soup.select('table')
            for table in tables:
                headers = table.select('td.colhead, th.colhead, td, th')
                h_txt = "".join([h.get_text().lower() for h in headers])
                
                # 宽容模式：只要有价格和项目/邀请等关键词
                if ('价格' in h_txt or '售价' in h_txt or 'cost' in h_txt or 'price' in h_txt) and \
                   ('项目' in h_txt or 'name' in h_txt or '邀请' in h_txt or 'item' in h_txt):
                    
                    rows = table.select('tr')
                    for row in rows:
                        r_txt = row.get_text().lower()
                        # 必须包含邀请
                        if '邀请' in r_txt and '换' not in r_txt and 'exchange' not in r_txt:
                            cells = row.select('td')
                            price = 0
                            for cell in cells:
                                ct = cell.get_text().strip()
                                m = re.search(r'^([\d,]+)$', ct)
                                if m:
                                    try:
                                        p = float(m.group(1).replace(',', ''))
                                        if p > 100: price = p
                                    except: pass
                            
                            if price > 0:
                                if '临时' in r_txt:
                                    result["temporary_invite_price"] = price
                                else:
                                    result["permanent_invite_price"] = price
                            
                            disabled_btn = row.select_one('input[type="submit"][disabled]')
                            if disabled_btn:
                                val = disabled_btn.get('value', '').strip()
                                if val and "积分" not in val and "不足" not in val:
                                    result["purchase_refusal_reason"] = f"商店限制: {val}"
                            
                            # 获取最低等级要求
                            if not result["min_class_required"]:
                                for cell in cells:
                                    ct_html = str(cell)
                                    if "最低" in ct_html and "等级" in ct_html:
                                        cls_m = re.search(r'class\s*=\s*[\'"]([A-Za-z]+)_Name[\'"]', ct_html)
                                        if cls_m:
                                            result["min_class_required"] = cls_m.group(1)
                                        else:
                                            txt_m = re.search(r'最低.*?等级[：:]\s*(?:<.*?>)?(.*?)(?:<|$)', cell.get_text())
                                            if txt_m:
                                                result["min_class_required"] = txt_m.group(1).strip()
                                        if result["min_class_required"]: break

            return result
        except Exception as e:
            logger.error(f"解析商店失败: {str(e)}")
            return result

    def parse_invite_page(self, site_info, session, home_response=None):
        recorded = RecordingSession(session)
        result = {"invite_status": {"can_invite": False, "permanent_count": 0,
                                    "temporary_count": 0}, "invitees": []}
        # 先确认页面结构，再读取当前用户 ID。
        # 登录、验证和网络失败不能作为不支持该站点的证据。
        try:
            response = home_response if home_response is not None else recorded.get(urljoin(site_info.get("url", ""), "index.php"), timeout=(10, 20))
        except requests.RequestException as error:
            return failure(result, f"检查站点结构时网络错误: {error}")
        reason = classify(response)
        if reason:
            return failure(result, reason)
        profile = inspect_response(response, site_info.get("url", ""))
        if profile["kind"] in ("dynamic_shell", "dynamic_page"):
            result["structure_tag"] = "dynamic_unresolved"
            return failure(result, DYNAMIC_REASON)
        if profile["kind"] == "invalid":
            return failure(result, "站点未返回有效 HTML，暂不判定站点结构")
        if profile["schema"] != "nexusphp":
            result["structure_tag"] = "unknown_structure"
            return failure(result, "非NexusPHP站点 (结构不匹配)，且无特定解析器")
        recorded.home_response = response
        result = super().parse_invite_page(site_info, recorded)
        # Optional shop 404s may be harmless, but a login/challenge page must
        # never become proof of an unsupported tracker, even with recovery off.
        for _, page in recorded.responses:
            blocked = bool(challenge_info(page) or getattr(page, "_nexus_challenge_error", None))
            reason = classify(page)
            if blocked or reason in (COOKIE_EXPIRED_REASON, TWO_FACTOR_REQUIRED_REASON):
                result.pop("structure_tag", None)
                result["challenge_blocked"] = blocked
                result["access_state"] = "challenge" if blocked else "login"
                return failure(result, reason)
        return apply_nexus_policies(self, site_info, recorded, result)

    def _parse_nexusphp_invite_page(self, site_name, html_content, is_next_page=False):
        primary = super()._parse_nexusphp_invite_page(site_name, html_content, is_next_page)
        soup = BeautifulSoup(html_content, "html.parser")
        custom = self._local_parse_nexusphp_invite_page(site_name, html_content, is_next_page, soup=soup)
        count_found = custom.pop('_invite_count_found', False)
        if custom.pop('_member_table_found', False):
            custom['invitees'] = _scoped_members(primary.get('invitees', []), custom['invitees'])
            primary['invitees'] = []
        result = merge_result(primary, custom)
        if count_found:
            for key in ('permanent_count', 'temporary_count'):
                result['invite_status'][key] = custom['invite_status'][key]
            if (result['invite_status'].get('reason', '').startswith('可用邀请数')
                    and custom['invite_status']['can_invite']):
                result['invite_status']['reason'] = '可用邀请数: ' + custom['invite_status']['reason']
        # A listing without a send form is not evidence of a permission denial.
        # Keep every explicit restriction; the live send-page check still runs.
        if (primary.get('invite_status', {}).get('reason') == '无法发送邀请，请手动查看原因'
                and custom.get('invite_status', {}).get('reason')):
            result['invite_status']['can_invite'] = custom['invite_status']['can_invite']
            result['invite_status']['reason'] = custom['invite_status']['reason']
        if not is_next_page:
            fields = account_bonus_fields(soup)
            result['invite_status']['bonus'] = fields.get('bonus')
            result['invite_status'].update(fields)
            result['bonus_complete'] = bool(fields)
            reason = invite_refusal(soup)
            available_form = soup.select_one('form[action*="takeinvite.php"] input[type="submit"]:not([disabled]), form[action*="takeinvite.php"] button[type="submit"]:not([disabled])')
            if reason and not available_form:
                result['invite_status'].update(can_invite=False, reason=reason)
        return compact_invite_result(result)

    def _parse_bonus_shop(self, site_name, html_content):
        local = self._local_parse_bonus_shop(site_name, html_content)
        result = merge_result(super()._parse_bonus_shop(site_name, html_content), local)
        # The inherited caller requires a number, including on a price-only page.
        result['bonus'] = local['bonus']
        return result

    def parse_invite_html(self, site_info, html_content):
        return self._parse_nexusphp_invite_page(site_info.get("name", ""), html_content)
