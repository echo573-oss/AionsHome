"""按原始消息所属窗口划分近期生活，不从摘要正文或模型输出猜收件人。"""

AION = 'aion'
CONNOR = 'connor'
GROUP = 'group'
AUDIENCES = (AION, CONNOR, GROUP)


def room_audience(room_type):
    return {'connor_1v1': CONNOR, 'group': GROUP}.get(room_type)


def record_audience(record, sources):
    """有缺失、混合或无法确认的来源时，不自动发送。"""
    if not record or record.get('audience_unverified'):
        return None
    ids = record.get('sources') or []
    if not isinstance(ids, list) or any(not isinstance(s, str) for s in ids):
        return None
    lanes = {sources.get(s) for s in ids if s != 'manual'}
    if len(lanes) != 1 or None in lanes:
        return None
    lane = next(iter(lanes))
    return lane if record.get('verified_audience', lane) == lane else None


def document_source_ids(document):
    records = [*document['entries'].values(), document.get('current_state') or {}]
    return {s for record in records if not record.get('deleted')
            for s in (record.get('sources') or []) if isinstance(s, str)}


async def source_audiences(db, source_ids, *, user_only=True):
    """确认消息实际存在；Lumi 私聊和群聊虽然同表，按房间类型区分。"""
    ids = {'private': set(), 'chatroom': set()}
    for sid in source_ids:
        scope, _, mid = sid.partition(':')
        if scope in ids and mid:
            ids[scope].add(mid)
    result = {}
    for scope, values in ids.items():
        mids = sorted(values)
        for start in range(0, len(mids), 400):
            chunk = mids[start:start+400]
            placeholders = ','.join('?' for _ in chunk)
            if scope == 'private':
                clause = " AND role='user'" if user_only else " AND role IN ('user','assistant')"
                sql = f'SELECT id FROM messages WHERE id IN ({placeholders})' + clause
            else:
                clause = " AND m.sender='user'" if user_only else " AND m.sender IN ('user','aion','connor')"
                sql = ('SELECT m.id,r.type FROM chatroom_messages m JOIN chatroom_rooms r ON r.id=m.room_id '
                       f'WHERE m.id IN ({placeholders})' + clause)
            for row in await (await db.execute(sql, chunk)).fetchall():
                lane = AION if scope == 'private' else room_audience(row[1])
                if lane:
                    result[f'{scope}:{row[0]}'] = lane
    return result


def view_for(document, sources, lanes):
    lanes = set(lanes).intersection(AUDIENCES)
    return {**document, 'entries': {key: value for key, value in document['entries'].items()
                                    if record_audience(value, sources) in lanes},
            'current_state': (document.get('current_state')
                              if record_audience(document.get('current_state'), sources) in lanes else None)}
