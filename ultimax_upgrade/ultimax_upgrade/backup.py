"""Create an online SQLite backup using a read-only connection."""
import argparse
import sqlite3
from pathlib import Path
from datetime import datetime, timezone
from contextlib import closing

p=argparse.ArgumentParser(description=__doc__)
p.add_argument('database',type=Path)
p.add_argument('destination',type=Path)
a=p.parse_args()
source=a.database.resolve()
if not source.is_file(): p.error('Source database does not exist')
a.destination.mkdir(parents=True,exist_ok=True)
output=a.destination / ('dockets-'+datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')+'.sqlite3')
with closing(sqlite3.connect(source.as_uri()+'?mode=ro',uri=True)) as src, closing(sqlite3.connect(output)) as dst:
    src.backup(dst)
    if dst.execute('PRAGMA integrity_check').fetchone()[0]!='ok': raise RuntimeError('Backup integrity check failed')
print(output)
