"""Small, offline helpers for tracker columns, rank colours and refusal text."""
import re
from itertools import chain, islice
from urllib.parse import unquote

from bs4 import BeautifulSoup, NavigableString, Tag

_TRADITIONAL = str.maketrans("戶郵傳載級註冊態啟認稱間線賬帳錄驗數餘獎勵禮請暫體匯報後時種當純", "户邮传载级注册态启认称间线账账录验数余奖励礼请暂体汇报后时种当纯")
_RANKS = {name.casefold(): name for name in (
    "Peasant", "User", "PowerUser", "EliteUser", "CrazyUser", "InsaneUser", "VeteranUser",
    "ExtremeUser", "UltimateUser", "NexusMaster", "VIP", "SVIP", "Retiree", "Uploader",
    "Moderator", "Administrator", "Sysop", "StaffLeader")}
_RANKS.update({name.casefold(): name + "User" for name in ("Power", "Elite", "Crazy", "Insane", "Veteran", "Extreme", "Ultimate")})
_COLOURS = {"black": "#000000", "white": "#ffffff", "red": "#ff0000", "blue": "#0000ff", "green": "#008000", "purple": "#800080", "orange": "#ffa500"}
_AMOUNT = r'(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?'
_NOTICE_HEADING = re.compile(
    r'^(?:对不起|對不起|很抱歉|抱歉|错误|錯誤|Sorry|Error)[，,:：。.!！\s]*',
    re.IGNORECASE,
)


_ACCOUNT_BAR = ('#info_block, #userinfo, #top-account-widget, #top-stats-bar, '
                '#user-info-panel, #user-info-pannl, .menu-base-info-items, .site-userbar, td.bottom, '
                '.top-account-stats, a.top-stat, a.top-account-stat-bonus')
_LABEL = r'[A-Za-z\u3400-\u9fff][A-Za-z\u3400-\u9fff ]{0,31}'
_BALANCE_TEXT = re.compile(rf'({_LABEL}?)\s*(?:[:：]\s*|\s+)({_AMOUNT})', re.I)
_BRACKET_BALANCE = re.compile(rf'({_LABEL}?)\s*[:：]?\s*[(（]\s*({_AMOUNT})\s*[)）]')
_KNOWN_CURRENCY = (r'魔力(?:值|豆)?|[积積]分|bonus(?: points)?|credits|工分|蝌蚪|爆米花|'
                   r'欢乐值|杏仁值|UCoin|麦粒|银元|电力值|松子值?|憨豆|茉莉|蟹币值?|鲸币|'
                   r'灵石|冰晶|魅力值|猫粮|星焱|音浪|金?元宝|电影票')
_TEXT_BALANCE = re.compile(
    rf'(?<![A-Za-z_\u3400-\u9fff])({_KNOWN_CURRENCY})\s*(?:\[[^\]]{{0,20}}\]\s*){{0,3}}[:：]\s*({_AMOUNT})(?![,\.\w])', re.I)
_NON_CURRENCY = re.compile(r'每|小[时時]|[时時]魔|做[种種]|[价價]格|[购購][买買]|邀请|邀請|商店|商城|签到|簽到|'
                           r'上[传傳]|下[载載]|分享率|使用|明[细細]|[详詳][情細]|history|hour|rate|price|cost|shop|invite|spent|earned|details', re.I)


def _bonus_fields(amount, label=''):
    if not re.fullmatch(_AMOUNT, amount) or len(amount) > 64:
        return {}
    numeric = amount.replace(',', '')
    fields = {'bonus': float(numeric) if '.' in numeric else int(numeric)}
    label = label.strip().rstrip(' :：')
    if re.fullmatch(_LABEL, label) and not _NON_CURRENCY.search(label):
        fields['bonus_label'] = label
    return fields


def _labelled_balance(text):
    for pattern in (_BRACKET_BALANCE, _BALANCE_TEXT):
        match = pattern.fullmatch(text.strip())
        if match and not _NON_CURRENCY.search(match[1]):
            return _bonus_fields(match[2], match[1])
    return {}


def _linked_balance(link):
    # For compact displays the tooltip can be the only unrounded amount.
    content = link.get_text(' ', strip=True)
    for text in (link.get('title', ''), link.get('aria-label', ''), content):
        fields = _labelled_balance(text)
        if fields:
            return fields
    fields = _bonus_fields(content)
    previous = link.find_previous_sibling()
    if fields:
        caption = link.get('aria-label') or link.get('title', '')
        if caption and _NON_CURRENCY.search(caption):
            return {}
        if re.fullmatch(_LABEL, caption.strip()):
            label = caption
        elif previous is not None and previous.name == 'svg':
            title = previous.find('title')
            label = title.get_text(strip=True) if title else ''
        elif previous is not None and previous.name == 'img':
            label = previous.get('alt', '')
        else:
            # The currency caption can precede the amount link in a text node.
            prefix = link.previous_sibling
            caption = re.search(rf'({_KNOWN_CURRENCY})\s*[:：]\s*$', str(prefix), re.I) if isinstance(prefix, NavigableString) else None
            label = caption[1] if caption else ''
        return _bonus_fields(content, label)
    # Classic NexusPHP displays the amount just after the shop action(s).
    if previous is not None and 'color_bonus' in previous.get('class', []):
        label = previous.get_text(' ', strip=True)
        if _NON_CURRENCY.search(label):
            return {}
        for sibling in islice(link.next_siblings, 5):
            if isinstance(sibling, Tag):
                if sibling.name == 'a' and sibling.get_text(strip=True) in ('使用', '详情', '明细', '詳情', '明細'):
                    continue
                break
            tail = str(sibling).strip()
            if tail in ('', '][', ']', '['):
                continue
            match = re.fullmatch(rf'\]?\s*[:：]\s*({_AMOUNT})', tail)
            return _bonus_fields(match[1], label) if match else {}
    return {}


def account_bonus_fields(soup):
    """Return the verified owner's balance and any currency caption printed with it."""
    direct = {}
    for node in soup.select('#qingwa-bonus, .site-userbar__compact-metric--bonus, #magic_num, #self_bonus'):
        for attr in ('title', 'aria-label'):
            fields = _labelled_balance(node.get(attr, ''))
            if fields:
                return fields
        direct = _bonus_fields(node.get_text(' ', strip=True))
        if direct:
            break

    bars = soup.select(_ACCOUNT_BAR)
    bar_ids = {id(bar) for bar in bars}
    for link in soup.select('a[href*="mybonus.php"]'):
        if not re.match(r'^(?:[^?#]*/)?mybonus\.php(?:[?#]|$)', link['href'], re.I):
            continue
        # A nested members table does not belong to the surrounding account bar.
        in_bar = False
        for parent in chain((link,), link.parents):
            if id(parent) in bar_ids:
                in_bar = True
                break
            if parent.name == 'table':
                break
        # A navigation link can carry both the balance and its currency label.
        fields = _linked_balance(link) if in_bar else {}
        if (not in_bar and not link.find_parent(['table', 'form'])
                and (link.find_parent(['nav', 'ul']) or link.parent is soup)):
            fields = _labelled_balance(link.get('title', '')) or _labelled_balance(link.get_text(' ', strip=True))
        if fields and (not direct or fields['bonus'] == direct['bonus']):
            return fields
    if direct:
        return direct
    for bar in bars:
        if bar.name == 'a' or bar.find('table'):
            continue
        text = bar.get_text(' ', strip=True)
        for match in _TEXT_BALANCE.finditer(text):
            before, after = text[max(0, match.start() - 16):match.start()], text[match.end():match.end() + 16]
            if re.search(r'每小[时時]|[时時]魔|做[种種]|per\s*hour', before, re.I) or re.match(r'\s*(?:/\s*h|每小[时時]|per\s*hour)', after, re.I):
                continue
            return _bonus_fields(match[2], match[1])
    return {}


def account_bonus(soup):
    return account_bonus_fields(soup).get('bonus')


def shop_bonus_fields(soup):
    """A shop can state the owner's current balance directly above its offers."""
    fields = account_bonus_fields(soup)
    if fields:
        return fields
    for node in soup.select('td.text, h1, h2, h3, p, .bonus-balance') or [soup]:
        if node.find(['table', 'tr']):
            continue
        text = node.get_text(' ', strip=True)
        match = re.search(rf'(?:用(?:你|您)的\s*)?({_LABEL}?)\s*[(（]\s*(?:当前|當前)\s*[:：]?\s*({_AMOUNT})\s*[)）]', text)
        if match and not _NON_CURRENCY.search(match[1]):
            return _bonus_fields(match[2], match[1])
        match = re.fullmatch(rf'(?:当前|當前|你的|您的)\s*({_LABEL}?)\s*[:：]\s*({_AMOUNT})', text)
        if match and not _NON_CURRENCY.search(match[1]):
            return _bonus_fields(match[2], match[1])
        match = re.fullmatch(rf'(?:当前|當前|目前)\s*[:：]?\s*({_AMOUNT})\s*个?\s*({_KNOWN_CURRENCY})', text, re.I)
        if match:
            return _bonus_fields(match[1], match[2])
        match = _TEXT_BALANCE.fullmatch(text)
        if match:
            return _bonus_fields(match[2], match[1])
    return {}


def _invite_denial(text):
    invite = r'(?:邀请|邀請|invit(?:e|ation|ations)?)'
    negative = r'(?:不能|无法|無法|不可|无权|無權|不允许|不允許|不足|不够|不夠|未达|未達|关闭|關閉|暂停|暫停|禁止|cannot|not allowed|insufficient|closed|must|need)'
    return bool(re.search(negative + r'.{0,80}' + invite + '|' + invite + r'.{0,80}' + negative +
                          r'|(?:只有|仅限|僅限|或以上|及以上|至少).{0,100}' + invite +
                          r'|(?:没有|沒有)(?:(?:剩余|可用|足够|足夠).{0,8}|.{0,12}(?:权限|權限|资格|資格).{0,12})' + invite +
                          r'|(?:没有|沒有)' + invite + r'(?:权限|權限)', text, re.I))


def _nexus_notice_cells(soup):
    """Find the message table paired with a standard NexusPHP error heading."""
    for heading in soup.select('td.embedded > h2'):
        if not _NOTICE_HEADING.fullmatch(heading.get_text(' ', strip=True)):
            continue
        table = heading.find_next_sibling()
        if table is not None and table.name == 'table':
            yield from table.select('td.text')


def invite_refusal(soup):
    """Read the invite dialog first, then check other known refusal markup."""
    selectors = ('.error, #error, .error-message, .alert-danger, .alert-error, [role="alert"]',
                 'p, td.text, td.embedded, td[colspan], font[color="red"], .text')
    generic = {'无法发送邀请，请手动查看原因', '发送邀请', '邀请', 'Send invitation'}
    bars = {'info_block', 'nav_block', 'userinfo', 'qingwa_info', 'footer'}
    for nodes in chain((_nexus_notice_cells(soup),), (soup.select(selector) for selector in selectors)):
        candidates = []
        for node in nodes:
            ancestors = [node, *node.parents]
            if any(parent.name in {'script', 'style', 'nav', 'header', 'footer'} or parent.get('id') in bars or
                   set(parent.get('class', [])) & {'site-userbar', 'userbar', 'navigation', 'footer'} for parent in ancestors):
                continue
            if node.select_one('input[type="password"], #info_block, #nav_block, .site-userbar'):
                continue
            text = re.sub(r'\s+', ' ', node.get_text(' ', strip=True)).strip()
            if not text or len(text) > 240 or text in generic:
                continue
            if not _invite_denial(text):
                continue
            text = _NOTICE_HEADING.sub('', text, count=1)
            if text and text not in generic:
                candidates.append(compact_invite_reason(text))
        if candidates:
            return min(candidates, key=len)
    return ''


def column_name(value):
    return re.sub(r"[\s↑↓↕▲▼]", "", str(value).translate(_TRADITIONAL)).casefold()


def member_email(cell):
    protected = cell.select_one("[data-cfemail]")
    if protected:
        try:
            raw = bytes.fromhex(protected["data-cfemail"])
            decoded = bytes(value ^ raw[0] for value in raw[1:]).decode("utf-8")
            if re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", decoded):
                return decoded
        except (ValueError, UnicodeError, IndexError):
            pass
    mail = cell.select_one('a[href^="mailto:"]')
    if mail:
        return unquote(mail["href"].split(":", 1)[1].split("?", 1)[0])
    text = cell.get_text(" ", strip=True)
    return "" if text.casefold() in {"[email protected]", "email protected"} else text


def _colour(value):
    value = value.strip().casefold().replace("!important", "").strip()
    if value in _COLOURS:
        return _COLOURS[value]
    if re.fullmatch(r"#[0-9a-f]{3}", value):
        return "#" + "".join(c * 2 for c in value[1:])
    match = re.fullmatch(r"rgb\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*\)", value)
    if match and all(int(part) <= 255 for part in match.groups()):
        return "#" + "".join(f"{int(part):02x}" for part in match.groups())
    return value


def rank_palette(soup):
    """Only use colour→rank mappings actually declared in this document."""
    palette = {}
    for style in soup.find_all("style"):
        for selector, declarations in re.findall(r"([^{}]+)\{([^{}]+)\}", style.get_text()):
            colour = re.search(r"(?:^|;)\s*color\s*:\s*([^;]+)", declarations, re.I)
            if not colour:
                continue
            names = re.findall(r"\.([A-Za-z]+)_Name\b", selector, re.I)
            for name in names:
                rank = _RANKS.get(name.casefold())
                if rank:
                    key = _colour(colour.group(1))
                    palette[key] = rank if key not in palette or palette[key] == rank else None
    return palette


def member_level(cell, palette):
    """Explicit columns win; this is a fallback for styled username markup."""
    link = cell.select_one('a[href*="userdetails.php"]') or cell.select_one("a")
    if not link:
        return ""
    tags = [link, *link.find_all(["span", "font", "b", "strong"])]
    for tag in tags:
        for name in tag.get("class", []):
            if name.casefold().endswith("_name") and name.casefold() not in {"userclass_name", "username"}:
                base = name[:-5]
                return _RANKS.get(base.casefold(), base)
        title = re.sub(r"[\s_]", "", tag.get("title", "")).casefold()
        if title in _RANKS:
            return _RANKS[title]
    for tag in tags:
        match = re.search(r"(?:^|;)\s*color\s*:\s*([^;]+)", tag.get("style", ""), re.I)
        value = match.group(1) if match else tag.get("color", "")
        if value and palette.get(_colour(value)):
            return palette[_colour(value)]
    return ""


def compact_invite_reason(value):
    text = re.sub(r"[\t\r\n ]+", " ", str(value or "")).strip()
    text = re.sub(r"(?<=[\u3400-\u9fff])\s+(?=[\u3400-\u9fff])", "", text)
    # A page title/account name before a courtesy heading is not the refusal.
    courtesy = re.split(r'(?:对不起|對不起|很抱歉|抱歉|Sorry)[，,:：。.!！\s]*', text, maxsplit=1, flags=re.I)
    if len(courtesy) == 2 and _invite_denial(courtesy[1]):
        text = courtesy[1].strip()
    text = re.split(r'(?:请\s*|請\s*)?(?:点击\s*|點擊\s*)?(?:这里|這裡).{0,80}?返回', text, maxsplit=1)[0].strip()
    if _invite_denial(text):
        text = re.sub(r'\s*[:：;][-^]?[（(]\s*$', '', text).strip()
    # Keep the restriction; bonus/buyable counts already have their own fields.
    text = re.split(r"[，,]\s*(?:但)?(?:您|你)的(?:魔力值|魔力|积分)[^。]*?(?:可|能)购买", text, maxsplit=1)[0].strip()
    match = re.search(r"(?:只有|仅限|僅限)[^。！？\n]{0,180}?(?:才能|才可以|才可|方可)(?:发送|發送|发出|發出|发放|發放|发)?(?:邀请|邀請)(?:其他人加入[^。！？\n]{0,40})?[。！!]?", text)
    if match:
        return match.group(0).strip()
    return text


def compact_invite_result(result):
    status = result.get("invite_status") if isinstance(result, dict) else None
    if isinstance(status, dict) and status.get("reason"):
        status["reason"] = compact_invite_reason(status["reason"])
    return result


def supplement_account_bonus(result, html):
    """Fill missing account fields on trackers with their own shop parser."""
    fields = account_bonus_fields(BeautifulSoup(html, "html.parser"))
    if fields:
        status = result["invite_status"]
        shop = status.get("bonus")
        amount = fields["bonus"]
        # The header may round a balance that the shop displays in full.
        if (amount > 0 and amount == int(amount) and isinstance(shop, float)
                and not shop.is_integer() and abs(amount - shop) <= 0.5):
            fields["bonus"] = shop
        status.update(fields)
        result["bonus_complete"] = True
    return result
