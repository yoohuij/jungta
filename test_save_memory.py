import asyncio, sqlite3, tempfile, tracemalloc, json, zlib
from types import SimpleNamespace as NS
from contextlib import closing
from unittest.mock import AsyncMock
import antiraid, backup_settings

async def check():
    with tempfile.TemporaryDirectory(dir='.') as tmp:
        def database():
            return sqlite3.connect(tmp+'/db')
        async def members(limit):
            for i in range(3000):
                yield NS(id=i,bot=i==1,roles=[NS(id=55,managed=False,is_default=lambda:False)],extra=bytearray(2048))
        guild=NS(id=1,name='sample',fetch_channels=AsyncMock(return_value=[]),
                 fetch_roles=AsyncMock(return_value=[]),fetch_members=members)
        feature=antiraid.AntiRaid(NS(),database,lambda i:True)
        tracemalloc.start()
        await feature.save_backup(guild)
        print(antiraid.__file__,tracemalloc.get_traced_memory()[1]/1048576)
        tracemalloc.stop()
        saved,data,_=feature.backup(1)
        assert data['bot_ids']==[1] and len(data['members'])==3000
        if not hasattr(backup_settings, 'decode_backup'):
            return
        assert backup_settings.decode_backup('{"members":{"1":[]}}')['members']=={'1':[]}
        assert all(data['members'][str(i)] == [55] for i in range(3000))
        with closing(database()) as db, db:
            raw=db.execute("SELECT data FROM raid_backups").fetchone()[0]
            assert len(json.loads(raw)['member_chunks_v1'])==12
            db.execute("CREATE TRIGGER fail BEFORE INSERT ON raid_backups BEGIN SELECT RAISE(ABORT,'forced'); END")
        try:
            await feature.save_backup(guild)
        except sqlite3.IntegrityError as exc:
            assert str(exc)=='forced'
        else:
            raise AssertionError()
        assert feature.backup(1)==(saved,data,_)
        print('rollback and legacy OK')

if __name__=='__main__':
    asyncio.run(check())
