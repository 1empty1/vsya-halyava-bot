"""One rule per post type. Existing group switches remain the source of truth."""

GROUPS = {'caser', 'caser_wheel', 'upgrader', 'betboom', 'magicdrop', 'magic_raffle',
          'dogdrop', '100skins', 'jabka'}
HARRY = {'harry_deposit', 'harry_free', 'harry_unknown'}
GROUP_ONLY = {'cs2gold', 'dast.skin'}
RULES = GROUPS | HARRY | GROUP_ONLY
OWNER_ONLY = {'harry_free', 'harry_unknown'}
LABELS = {
    'magicdrop': 'MagicDrop · Промокоды', 'magic_raffle': 'MagicDrop · Розыгрыши',
    'caser_wheel': 'Caser · Колёса автора', 'caser': 'Caser · Билеты и ссылки',
    'upgrader': 'Upgrader', 'harry_deposit': 'HarryDropper · С депозитом',
    'harry_free': 'HarryDropper · Без депозита и регистрация',
    'harry_unknown': 'HarryDropper · Неясные условия', 'cs2gold': 'CS2Gold',
    'dogdrop': 'DogDrop', '100skins': '100Skins', 'jabka': 'Jabka',
    'betboom': 'BetBoom', 'dast.skin': 'DAST.SKIN',
}
AUDIENCES = {'owner': 'Владелец', 'group': 'Группа', 'subscribers': 'Подписчики'}


def category(key):
    if key in HARRY:
        return 'harrydropper'
    return {'caser_wheel': 'caser', 'magic_raffle': 'magicdrop'}.get(key, key)


def rule_for(key, text):
    header = text.partition('\n')[0].replace('<b>', '').replace('</b>', '')
    if key == 'magicdrop' and header.startswith('🎁 MagicDrop · Розыгрыш'):
        return 'magic_raffle'
    if key == 'caser' and header == '🎁 РОЗЫГРЫШ | Caser' and '\n🎡 Обычное колесо\n' in text:
        return 'caser_wheel'
    return key


def group_on(store, key):
    if key == 'harrydropper':
        return False
    if key == 'caser_wheel':
        default = store.get('group_delivery:caser')
    else:
        default = '0' if key in HARRY or key in ('upgrader', 'betboom', 'caser') else '1'
    return store.get('group_delivery:' + key, default) == '1'


def audience(store, key):
    default = 'owner' if key in OWNER_ONLY else '' if key in GROUP_ONLY else 'subscribers'
    personal = store.get('audience:' + key, default).split(',')
    return dict(owner='owner' in personal, group=group_on(store, key),
                subscribers='subscribers' in personal)


def legacy_owner(store, key):
    # Preserve the original HarryDropper opt-out until this rule is explicitly edited.
    return key in OWNER_ONLY and store.get('audience:' + key, None) is None


def valid(value):
    return (isinstance(value, dict) and value.keys() == AUDIENCES.keys()
            and all(type(v) is bool for v in value.values()))


def save(store, key, value, previous):
    if key not in RULES or not valid(value) or not valid(previous):
        raise ValueError('Проверь правило и получателей.')
    if previous != audience(store, key) or previous == value:
        raise ValueError('Правило изменилось. Обнови панель.')
    if value['owner'] and not store.harry_free_id:
        raise ValueError('Не настроен Telegram ID владельца.')
    personal = ','.join(k for k in ('owner', 'subscribers') if value[k])
    rows = [('audience:' + key, personal), ('group_delivery:' + key, str(int(value['group'])))]
    if key == 'caser':
        rows.append(('group_delivery:caser_wheel', str(int(group_on(store, 'caser_wheel')))))
    with store.db:
        store.db.executemany('INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)', rows)
    names = ' + '.join(label for k, label in AUDIENCES.items() if value[k])
    return LABELS[key] + ' · ' + (names or 'Рассылка выключена')
