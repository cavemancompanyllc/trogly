import sys
from contextlib import closing
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
from test_trogly_journal import hit, write_pair  # noqa: E402
from trogly_db import Ledger  # noqa: E402


def test_damage_only_credited_when_producer_is_hero(tmp_path):
    actions = [
        hit(1, 1, 7, damage=100),   # hero 1 produced it: credited to 1
        hit(1, 2, 7, damage=777),   # hero 1 listed, producer 2: not credited to 1
        hit(2, 2, 7, damage=50),    # credited to 2
    ]
    write_pair(tmp_path, "b1", actions=actions)
    with closing(Ledger(tmp_path)) as ledger:
        ledger.import_journal()
        rows = {r["hero_id"]: r["damage_dealt"] for r in
                ledger.connection.execute("SELECT hero_id, damage_dealt FROM battle_heroes")}
    assert rows[1] == 100
    assert rows[2] == 50
