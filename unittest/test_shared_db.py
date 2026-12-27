"""Changes that let this application share its database with the new application:
no long-lived sign-in or settings caches, r2: files readable, and the form/receipt
number counter incremented in the database rather than in process memory."""

import unittest
import uuid
import base

import asm3.cachedisk
import asm3.configuration
import asm3.dbfs
import asm3.dbupdate
import asm3.users


class FakeS3Client:
    def __init__(self, body=b"r2-bytes"):
        self.body = body
        self.calls = []

    def get_object(self, Bucket, Key):
        import io
        self.calls.append(("get_object", Bucket, Key))
        return {"Body": io.BytesIO(self.body)}

    def delete_object(self, Bucket, Key):
        self.calls.append(("delete_object", Bucket, Key))


def r2_storage(configured=True):
    st = asm3.dbfs.DBFSStorage(base.get_dbo(), "r2:uploads/%s" % uuid.uuid4().hex).o
    if configured:
        st.bucket, st.access_key_id, st.secret_access_key = "bghrc-media", "key", "secret"
        st.endpoint_url = "https://acct.eu.r2.cloudflarestorage.com"
    st.client = FakeS3Client()
    st._s3client = lambda: st.client
    return st


class TestR2Storage(unittest.TestCase):

    def setUp(self):
        # DBFSError is a web.HTTPError, which sets response headers on the request context
        import web062 as web
        web.ctx.headers = []

    def test_r2_url_uses_r2_storage(self):
        self.assertIsInstance(r2_storage(), asm3.dbfs.R2Storage)

    def test_unknown_scheme_still_rejected(self):
        with self.assertRaises(asm3.dbfs.DBFSError):
            asm3.dbfs.DBFSStorage(base.get_dbo(), "gcs:abc")

    def test_get_reads_key_after_prefix_without_dbname(self):
        st = r2_storage()
        url = "r2:uploads/%s" % uuid.uuid4().hex
        self.assertEqual(st.get(1, url), b"r2-bytes")
        self.assertEqual(st.client.calls, [("get_object", "bghrc-media", url[3:])])

    def test_get_unconfigured_raises_instead_of_using_s3_settings(self):
        st = r2_storage(configured=False)
        with self.assertRaises(asm3.dbfs.DBFSError):
            st.get(1, "r2:uploads/%s" % uuid.uuid4().hex)
        self.assertEqual(st.client.calls, [])

    def test_put_is_refused(self):
        with self.assertRaises(asm3.dbfs.DBFSError):
            r2_storage().put(1, "photo.jpg", b"x")

    def test_delete_leaves_object_in_r2(self):
        st = r2_storage()
        st.delete("r2:uploads/%s" % uuid.uuid4().hex)
        self.assertEqual(st.client.calls, [])


class TestUserValidNotCached(unittest.TestCase):

    def test_disable_takes_effect_immediately(self):
        dbo = base.get_dbo()
        self.assertTrue(asm3.users.is_user_valid(dbo, "user"))
        try:
            dbo.execute("UPDATE users SET DisableLogin = 1 WHERE UserName = 'user'")
            self.assertFalse(asm3.users.is_user_valid(dbo, "user"))
        finally:
            dbo.execute("UPDATE users SET DisableLogin = 0 WHERE UserName = 'user'")
        self.assertTrue(asm3.users.is_user_valid(dbo, "user"))

    def test_unknown_user(self):
        self.assertFalse(asm3.users.is_user_valid(base.get_dbo(), "nobody-%s" % uuid.uuid4().hex))


class TestConfigCacheShort(unittest.TestCase):

    def test_settings_cached_for_seconds_not_an_hour(self):
        puts = []
        orig_get, orig_put = asm3.cachedisk.get, asm3.cachedisk.put
        asm3.cachedisk.get = lambda *a, **k: None
        asm3.cachedisk.put = lambda key, path, value, ttl: puts.append((key, ttl))
        try:
            asm3.configuration.get_map(base.get_dbo())
        finally:
            asm3.cachedisk.get, asm3.cachedisk.put = orig_get, orig_put
        self.assertEqual(puts, [("config", 10)])


class TestPostgresCounter(unittest.TestCase):
    """DatabasePostgreSQL.get_id_cache_pk, with the database calls faked."""

    def _dbo(self, update_returns):
        import asm3.db
        dbo = asm3.db.get_dbo("POSTGRESQL")
        dbo.sql = []
        dbo.query_int = lambda sql, params=None: (dbo.sql.append((sql, params)), update_returns)[1]
        dbo.execute = lambda sql, params=None, override_lock=False: dbo.sql.append((sql, params))
        dbo.get_id_max = lambda table, idcol="ID": 42
        return dbo

    def test_increments_in_one_atomic_statement(self):
        dbo = self._dbo(82)
        self.assertEqual(dbo.get_id_cache_pk("collationid", "SELECT MAX(CollationID) FROM onlineformincoming"), 82)
        self.assertEqual(dbo.sql, [("UPDATE primarykey SET NextID = NextID + 1 WHERE TableName = ? RETURNING NextID", ["collationid"])])

    def test_missing_counter_row_starts_from_highest_used(self):
        dbo = self._dbo(0)
        self.assertEqual(dbo.get_id_cache_pk("receiptnum"), 42)
        self.assertEqual(dbo.sql[-1], ("INSERT INTO primarykey (TableName, NextID) VALUES (?, ?)", ("receiptnum", 42)))


class FakePgConnection:
    def __init__(self, log):
        self.log, self.autocommit = log, False

    def cursor(self):
        conn = self
        class Cursor:
            description = [("N",)]
            rowcount = 1
            def execute(self, sql, params=None):
                conn.log.append((sql, conn.autocommit))
            def fetchall(self):
                return [(1,)]
            def close(self):
                pass
        return Cursor()

    def commit(self):
        pass

    def rollback(self):
        pass

    def close(self):
        pass


class TestPostgresReadAutocommit(unittest.TestCase):
    """Single-statement reads skip BEGIN/COMMIT round trips; execute() keeps its transaction."""

    def _dbo(self):
        import asm3.db
        dbo = asm3.db.get_dbo("POSTGRESQL")
        dbo.log = []
        dbo.connect = lambda: FakePgConnection(dbo.log)
        return dbo

    def test_reads_autocommit(self):
        dbo = self._dbo()
        dbo.query("SELECT 1")
        dbo.query_int("SELECT 1")
        dbo.query_tuple_columns("SELECT 1")
        self.assertEqual([ac for _, ac in dbo.log], [True, True, True])

    def test_execute_keeps_transaction(self):
        dbo = self._dbo()
        dbo.execute("UPDATE animal SET Archived = 0 WHERE ID = 0")
        self.assertEqual([ac for _, ac in dbo.log], [False])

    def test_shared_connection_untouched(self):
        dbo = self._dbo()
        dbo.connection = FakePgConnection(dbo.log)
        dbo.query("SELECT 1")
        self.assertFalse(dbo.connection.autocommit)


class TestPostgresReadRetry(unittest.TestCase):
    """A SELECT that hits a dropped connection is retried once; writes are not."""

    def _dbo(self, failures):
        import asm3.db, psycopg2
        dbo = asm3.db.get_dbo("POSTGRESQL")
        dbo.log, left = [], [failures]
        def connect():
            conn = FakePgConnection(dbo.log)
            if left[0] > 0:
                left[0] -= 1
                def boom():
                    class Dead:
                        def execute(self, sql, params=None):
                            raise psycopg2.OperationalError("server closed the connection unexpectedly")
                        def close(self):
                            pass
                    return Dead()
                conn.cursor = boom
            return conn
        dbo.connect = connect
        return dbo

    def test_select_retried_once(self):
        dbo = self._dbo(1)
        self.assertEqual(dbo.query_int("SELECT 1"), 1)

    def test_select_gives_up_after_one_retry(self):
        import psycopg2
        with self.assertRaises(psycopg2.OperationalError):
            self._dbo(2).query_int("SELECT 1")

    def test_update_returning_not_retried(self):
        import psycopg2
        with self.assertRaises(psycopg2.OperationalError):
            self._dbo(1).query_int("UPDATE primarykey SET NextID = NextID + 1 WHERE TableName = 'x' RETURNING NextID")


class TestDailyJobRebuild(unittest.TestCase):
    """The daily job may only rebuild views and sequences when the version changes: on a shared
    database this app's login doesn't own them, and the failure stops the rest of the job."""

    def setUp(self):
        dbo = base.get_dbo()
        stored = asm3.configuration.db_view_seq_version(dbo)
        self.addCleanup(asm3.configuration.db_view_seq_version, dbo, stored)

    def test_no_rebuild_when_version_is_current(self):
        dbo = base.get_dbo()
        asm3.configuration.db_view_seq_version(dbo, asm3.dbupdate._dbupdates_latest_ver(dbo))
        self.assertFalse(asm3.dbupdate.check_for_view_seq_changes(dbo))

    def test_rebuild_when_version_is_older(self):
        dbo = base.get_dbo()
        asm3.configuration.db_view_seq_version(dbo, asm3.dbupdate._dbupdates_latest_ver(dbo) - 1)
        self.assertTrue(asm3.dbupdate.check_for_view_seq_changes(dbo))
