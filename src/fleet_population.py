"""Count roster members; unlinked website accounts never increase the total."""


def identity(value):
    if isinstance(value, bool):
        return None
    value = str(value or '').strip()
    return str(int(value)) if value.isascii() and value.isdigit() and int(value) > 0 else None


def population(accounts, rosters):
    parents = {}

    def find(key):
        parents.setdefault(key, key)
        while parents[key] != key:
            parents[key] = parents[parents[key]]
            key = parents[key]
        return key

    def add(row):
        keys = [(kind, identity(value)) for kind, value in row.items()]
        keys = [key for key in keys if key[1] is not None]
        if not keys:
            raise ValueError('Roster entry has no stable identity')
        for key in keys[1:]:
            parents[find(key)] = find(keys[0])
        return find(keys[0])

    account_keys = [add(row) for row in accounts]
    member_keys = []
    for roster in rosters:
        for row in roster:
            member_keys.append(add(row))
    members = {find(key) for key in member_keys}
    registered = len(members & {find(key) for key in account_keys})
    total = len(members)
    return {'tot': total, 'registered': registered, 'external': total - registered}
