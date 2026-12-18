"""Put a signed-in test user into the firmware root's KoboReader.sqlite (stop Nickel first).

A made-up account that only the local stub knows: no real account and no real token. Backs the
database up to BACKUP first (sqlite backup API, so the WAL is included).

SPDX-License-Identifier: MIT
usage: python3 sign-in.py DB BACKUP
"""
import sqlite3
import sys

db, backup = sys.argv[1], sys.argv[2]
src = sqlite3.connect(db)
dst = sqlite3.connect(backup)
src.backup(dst)
dst.close()

USER_ID = "5a1e0000-0000-4000-8000-000000000001"
USER_KEY = "5a1e0000-0000-4000-8000-0000000000aa"
src.execute("delete from user")
src.execute(
    "insert into user (UserID, UserKey, UserDisplayName, UserEmail, HasMadePurchase, IsOneStoreAccount,"
    " IsChildAccount, RefreshToken, AuthToken, AuthType, KoboAccessToken, KoboAccessTokenExpiry,"
    " IsLibraryMigrated, AnnotationsMigrated)"
    " values (?, ?, 'Emu Reader', 'reader@example.invalid', 'false', 'false', 'false',"
    " 'stub-refresh-token', 'stub-access-token', 'Bearer', 'stub-access-token',"
    " '2030-01-01T00:00:00Z', 'true', 'true')",
    (USER_ID, USER_KEY))
src.commit()
print(list(src.execute("select UserID, UserKey, UserDisplayName, AuthToken, KoboAccessTokenExpiry from user")))
src.close()
