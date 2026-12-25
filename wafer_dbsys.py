import sqlite3
import contextlib
import json
import zlib
import base64
import threading
import time
import secrets

from pathlib import Path

from .wafer_util import *


THISDIR = Path(__file__).parent



def convert_boolean(value):
	return bool(int(value))



class BasicDBConnection(NamedPrint):
	PRAGMA = (
		'PRAGMA journal_mode = WAL;',
		'PRAGMA foreign_keys = ON;',
		'PRAGMA synchronous =  NORMAL;',
		'PRAGMA busy_timeout = 6967;',
	)

	def __init__(self, dbpath, auto_commit=False):
		self.dbpath = dbpath

		self._connection = None
		self._begin = None
		self._cursor_obj = None
		self._exec = None
		self._exec_many = None
		self._exec_script = None
		self._commit = None
		self._close = None

		self._fetchone = None
		self._fetchall = None

		self.auto_commit = auto_commit

	@staticmethod
	def _empty(*args, **kwargs):
		pass

	@staticmethod
	def iter_results(cursor, batch_size=420, do_close=True):
		try:
			while (rows := cursor.fetchmany(batch_size)):
				for r in rows:
					yield dict(r)
		finally:
			if do_close:
				cursor.close()

	@contextlib.contextmanager
	def temp_cursor(self):
		cur = self.connection.cursor()
		try:
			yield cur
		finally:
			cur.close()

	@classmethod
	def db_html(cls, db_fpath, tplate_dir, tables=None):
		result_data = []

		with cls(db_fpath) as dbcon:
			if not tables:
				tables = tuple(
					row[0] for row in

					dbcon.exec("""
						SELECT name
						FROM sqlite_schema
						WHERE type = 'table'
							AND name NOT LIKE 'sqlite_%'
					""")
					.fetchall()
				)

			for table_id in tables:
				tdata = {
					'tname': table_id,
					'content': [],
				}

				dbcon.exec(
					f"""PRAGMA table_info({table_id})"""
				)

				tdata['layout'] = [
					i[1] for i in dbcon.fetchall()
				]

				dbcon.exec(
					f"""SELECT * FROM {table_id};"""
				)

				for trow in dbcon.fetchall():
					tdata['content'].append(
						[i[1] for i in dict(trow).items()]
					)

				result_data.append(tdata)

		tplate_dir = Path(tplate_dir)

		html = (
			(tplate_dir / 'base_page.html')
			.read_bytes()
			.replace(
				b'@report_style@',
				(tplate_dir / 'style.css').read_bytes()
			)
		)

		script = (
			(tplate_dir / 'script.js')
			.read_bytes()
			.replace(
				b'@tables@',
				base64.b64encode(
					zlib.compress(
						json.dumps(result_data).encode(),
						level=9
					)
				)
			)
		)

		return html.replace(
			b'@report_script@',
			script
		)

	@property
	def connection(self):
		if self._connection:
			return self._connection

		sqlite3.register_converter('BOOLEAN', convert_boolean)

		self._connection = sqlite3.connect(
			str(self.dbpath),
			check_same_thread=False,
		)
		self._connection.row_factory = sqlite3.Row

		for cmd in self.PRAGMA:
			self._connection.execute(cmd)

		return self._connection

	@property
	def cursor_obj(self):
		if self._cursor_obj:
			return self._cursor_obj

		self._cursor_obj = self.connection.cursor()
		return self._cursor_obj

	@property
	def exec(self):
		if self._exec:
			return self._exec

		self._exec = self.cursor_obj.execute
		return self._exec

	@property
	def exec_many(self):
		if self._exec_many:
			return self._exec_many

		self._exec_many = self.cursor_obj.executemany
		return self._exec_many

	@property
	def exec_script(self):
		if self._exec_script:
			return self._exec_script

		self._exec_script = self.cursor_obj.executescript
		return self._exec_script

	@property
	def commit(self):
		if self._commit:
			return self._commit

		if not self._connection:
			return self._empty

		self._commit = self.connection.commit
		return self._commit

	@property
	def close(self):
		if self._close:
			return self._close

		if not self._connection:
			return self._empty

		self._close = self.connection.close
		return self._close

	@property
	def fetchone(self):
		if self._fetchone:
			return self._fetchone

		self._fetchone = self.cursor_obj.fetchone
		return self._fetchone

	@property
	def fetchall(self):
		if self._fetchall:
			return self._fetchall

		self._fetchall = self.cursor_obj.fetchall
		return self._fetchall


	def finish(self, e_type, e_value, e_traceback):
		if self._connection and e_type and issubclass(e_type, sqlite3.Error):
			self._connection.rollback()
			self.close()

		if self._connection and self.auto_commit:
			self._connection.commit()

	def __enter__(self):
		return self

	def __exit__(self, *args):
		self.finish(*args)



class WaferClockedDB(NamedPrint):
	DEFAULT_DB_TIMEOUT_S = 15.000

	def __init__(self, timer=None):
		self._timer = timer or threading.Timer
		self.con_dict = TDict()

	def timer(self, *args, **kwargs):
		timer = self._timer(*args, **kwargs)
		timer.start()
		return timer

	def close_db(self, tgt_key):
		self.nprint('Closing DB on timeout', tgt_key)

		with self.con_dict.edit() as con_dict:
			if not (tgt_key in con_dict):
				return

			db_con, th_lock = con_dict[tgt_key]
			del con_dict[tgt_key]

		with th_lock:
			db_con.close()

	def spawn(self, tgt_fpath):
		tgt_fpath = str(tgt_fpath)

		with self.con_dict.edit() as con_dict:
			if not (tgt_fpath in con_dict):
				# self.nprint('SPAWNING DB CONNECTION ------------------')

				con_dict[tgt_fpath] = (
					BasicDBConnection(tgt_fpath),
					threading.Lock(),
				)

				self.timer(
					self.DEFAULT_DB_TIMEOUT_S,
					self.close_db,
					args=(
						tgt_fpath,
					)
				)

			return con_dict[tgt_fpath]

	@contextlib.contextmanager
	def con(self, tgt_fpath, auto_commit=False):
		db_con, th_lock = self.spawn(tgt_fpath)

		try:
			with th_lock:
				yield db_con

				if auto_commit:
					db_con.commit()
		except sqlite3.Error as e:
			try:
				db_con.rollback()
			except:
				pass

			self.close_db(tgt_fpath)

			raise e



class DBTableActions(NamedPrint):
	TABLE_ACTIONS = ()

	def __enter__(self):
		for table_id in self.TABLE_ACTIONS:
			setattr(
				self,
				f'ta_{table_id}',
				DBActionsGeneric(
					table_id,
					self.db_con
				)
			)

		return self

	def __exit__(self, e_type, e_val, e_trace):
		for table_id in self.TABLE_ACTIONS:
			setattr(
				self,
				f'ta_{table_id}',
				None
			)



class DBActionsGeneric:
	Q_SELECT_GENERIC = """
		SELECT *
		FROM  %table
		WHERE %col = ?;
	"""

	Q_UPDATE_GENERIC = """
		UPDATE %table
		SET %tgt_col = ?
		WHERE %search_col = ?;
	"""

	Q_DELETE_GENERIC = """
		DELETE FROM %table
		WHERE %search_col = ?;
	"""


	Q_INSERT_GENERIC = """
		INSERT OR IGNORE INTO %table (%COLS)
		VALUES (%VALS);
	"""

	Q_INSERT_GENERIC_EMPTY = """
		INSERT OR IGNORE INTO %table DEFAULT VALUES
	"""


	Q_INSERT_RETURNING = """
		INSERT OR IGNORE INTO %table (%COLS)
		VALUES (%VALS)
		RETURNING *;
	"""

	Q_INSERT_RETURNING_EMPTY = """
		INSERT OR IGNORE INTO %table DEFAULT VALUES
		RETURNING *;
	"""


	def __init__(self, table, db_con):
		self.table = table
		self.db_con = db_con

	def select_generic_one(self, col_name, col_content):
		self.db_con.exec(
			self.Q_SELECT_GENERIC
			.replace('%table', self.table)
			.replace('%col', col_name),

			(col_content,)
		)

		if (result := self.db_con.fetchone()):
			return dict(result)

		return None

	def select_generic_all(self, col_name, col_content):
		with self.db_con.temp_cursor() as cursor:
			cursor.execute(
				self.Q_SELECT_GENERIC
				.replace('%table', self.table)
				.replace('%col', col_name),

				(col_content,)
			)

			for i in self.db_con.iter_results(cursor):
				yield i

	def update_generic(self, search, update):
		search_col, search_val = search
		upd_col, upd_val = update

		self.db_con.exec(
			self.Q_UPDATE_GENERIC
			.replace('%table', self.table)
			.replace('%tgt_col', upd_col)
			.replace('%search_col', search_col),

			(upd_val, search_val,)
		)

	def delete_generic(self, search_col, search_val):
		self.db_con.exec(
			self.Q_DELETE_GENERIC
			.replace('%table', self.table)
			.replace('%search_col', search_col),

			(search_val,)
		)

	def insert_generic(self, data=None):
		if not data:
			return self.db_con.exec(self.Q_INSERT_GENERIC_EMPTY)

		keys = data.keys()

		self.db_con.exec(
			self.Q_INSERT_GENERIC
			.replace('%table', self.table                      )
			.replace('%COLS',  ','.join(keys)                  )
			.replace('%VALS',  ','.join(f':{i}' for i in keys) ),
			data
		)

	def insert_returning(self, data=None):
		if not data:
			return (
				self.db_con.exec(
					self.Q_INSERT_RETURNING_EMPTY
					.replace('%table', self.table)
				)
				.fetchone()
			)

		keys = data.keys()

		return self.db_con.exec(
			self.Q_INSERT_RETURNING
			.replace('%table', self.table)
			.replace('%COLS', ','.join(keys))
			.replace('%VALS', ','.join(f':{i}' for i in keys)),
			data
		).fetchone()



class DBAUploadInstance(DBTableActions):
	SCHEME_FPATH = THISDIR / 'upload_instance.sql'

	Q_COUNT_MAX_RETRIES = """
		SELECT MAX(amount) FROM (
			SELECT COUNT(*) AS amount FROM journal
			GROUP BY chunk_index
		);
	"""

	Q_SEL_ALL_KV = """
		SELECT * FROM kv_params;
	"""

	TYPE_MAP_F = (
		int,
		str,
		None,
	)

	TYPE_MAP_R = (
		int,
		str,
		lambda _: _,
	)

	TABLE_ACTIONS = (
		'kv_params',
		'journal',
	)

	def __init__(self, db_con):
		self.db_con = db_con

	@classmethod
	def spawn(cls, parent_dir):
		with BasicDBConnection(parent_dir / 'upload_info.wafer', True) as dbcon:
			dbcon.exec_script(
				cls.SCHEME_FPATH.read_text()
			)

	def apply_params(self, prms):
		for p_k, p_v in (prms or {}).items():
			self.ta_kv_params.delete_generic('p_k', p_k)
			self.ta_kv_params.insert_generic({
				'p_k': str(p_k),
				'p_v': str(p_v),
				'p_t': self.TYPE_MAP_F.index(type(p_v)),
			})

	def list_params(self):
		self.db_con.exec(self.Q_SEL_ALL_KV)
		result = {}

		for pdata in self.db_con.fetchall():
			result[pdata['p_k']] = self.TYPE_MAP_R[pdata['p_t']](pdata['p_v'])

		return result

	def write_journal(self, prms):
		self.ta_journal.insert_generic(prms)

	def count_retries(self):
		self.db_con.exec(self.Q_COUNT_MAX_RETRIES)
		return self.db_con.fetchone()[0]



class DBAUserData(DBTableActions):
	SCHEME_FPATH = THISDIR / 'acl_data.sql'

	TABLE_ACTIONS = (
		'profiles',
		'tokens',
		'uploads',
		'masks',
		'mask_linkage',
	)

	Q_PULL_MASKS = """
		SELECT
			m.*,
			ml.idx
		FROM mask_linkage AS ml
		JOIN masks AS m
			ON m.mask_id = ml.mask_id
		WHERE ml.userid = ?
		ORDER BY ml.idx ASC;
	"""

	def __init__(self, db_con):
		self.db_con = db_con

	@classmethod
	def spawn(cls, parent_dir):
		with BasicDBConnection(parent_dir / 'acl.wafer', True) as dbcon:
			dbcon.exec_script(
				cls.SCHEME_FPATH.read_text()
			)

	def pull_masks(self, userid=None):
		return tuple(
			self.db_con.exec(
				self.Q_PULL_MASKS,

				(userid,)
			)
			.fetchall()
		)

	def apply_masks(self, userid, mask_id_array):
		self.ta_mask_linkage.delete_generic(
			'userid', userid
		)

		for idx, mask_id in enumerate(mask_id_array or ()):
			self.ta_mask_linkage.insert_generic({
				'userid':  userid,
				'mask_id': mask_id,
				'idx':     idx,
			})

	def spawn_token(self, userid, expires=None):
		token_data = secrets.token_urlsafe(54)

		unow = unix_now()

		self.ta_tokens.insert_generic({
			'userid':         userid,
			'token_data':     token_data,
			'created_tstamp': unow,
			'expires_tstamp': unow + (expires or S_YEAR),
		})

		return token_data





