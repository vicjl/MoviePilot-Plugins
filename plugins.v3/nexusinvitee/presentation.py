"""Compact member records shared by detail views and filtered exports."""
from .parsing import invitee_account_state

REMOVED_SITE_REASON = '[不再维护] 站点已被删除或离线'

# Light and dark inks for icons and the numbers they identify.
_INK = {
    'blue': ('#245fa8', '#94c5ff'),
    'teal': ('#096c66', '#68d9c8'),
    'green': ('#287044', '#85db9e'),
    'amber': ('#8b5409', '#f5bf73'),
    'red': ('#ae3c47', '#ffa0ab'),
    'purple': ('#73479e', '#d4acff'),
    'rose': ('#a53e70', '#ffa7d0'),
    'indigo': ('#52569b', '#b6bbff'),
}


def metric_ink(tone):
    light, _ = _INK[tone]
    return f'var(--nexus-ink-{tone}, {light})'


DARK_METRIC_STYLE = (
    '.v-theme--dark :is(.nexus-overview, .nexus-category-box, .nexus-card) {'
    + ''.join(f'--nexus-ink-{tone}:{dark};' for tone, (_, dark) in _INK.items()) + '}'
)


def cached_field(payload, key, field_type):
    """Read the first typed field, including an explicit empty list in a newer cache."""
    for _ in range(3):
        if not isinstance(payload, dict):
            break
        value = payload.get(key)
        if isinstance(value, field_type):
            return value
        payload = payload.get('data')
    return field_type()

_FIELDS = ('username', 'email', 'uploaded', 'downloaded', 'ratio', 'seeding', 'seeding_size',
           'seed_bonus', 'bonus', 'last_seed_report', 'last_seen', 'join_date', 'profile_url', 'ratio_health')


def is_offline_reason(reason):
    """Only explicit site-maintenance markers mean the site itself is offline."""
    text = str(reason or '').strip()
    return text.startswith('[不再维护]') or text in {
        '不再维护', '站点已离线', '站点已删除', '站点已被删除', '站点已被删除或离线', '站点已删除或离线',
    }


def focused_usernames(cache):
    names = cache.get('_global_focus_list')
    return [name for name in names if isinstance(name, str) and name] if isinstance(names, list) else []


def member_record(member, site_name=''):
    record = {key: member.get(key, '') for key in _FIELDS}
    record['site_name'] = site_name
    record['level'] = member.get('level') or member.get('class') or member.get('rank') or member.get('group') or ''
    state = invitee_account_state(member)
    record['account_state'] = state
    record['status_label'] = ('封禁' if state == 'disabled' else '未启用' if state == 'inactive' else
                              '警告' if member.get('ratio_health') in {'warning', 'danger'} else '正常')
    return record


def member_key(site_name, index):
    return f'{site_name}:{index}'


def member_store(cache):
    """Transmit each source member once, referenced by the two member views."""
    result = {}
    for site_name, wrapper in cache.items():
        value = wrapper.get('data', {}) if isinstance(wrapper, dict) else {}
        for index, member in enumerate(cached_field(value, 'invitees', list)):
            if isinstance(member, dict):
                result[member_key(site_name, index)] = member_record(member, site_name)
    return result
