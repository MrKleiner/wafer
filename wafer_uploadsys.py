import json
import uuid
import hashlib
import math
import contextlib

from pathlib import Path

from .wafer_util import *
from .wafer_exceptions import *
from .wafer_dbsys import (
	DBAUploadInstance,
	BasicDBConnection,
)

from .jag.jag_util import str_exception


class WaferFileUploadChunkWriter(NamedPrint):
	def __init__(self, chunk_instance, declared_hash_hex):
		self.chunk_instance = chunk_instance
		self.chunk_size =     chunk_instance.chunk_array.chunk_size
		self.chunk_fpath =    chunk_instance.chunk_fpath

		self.declared_hash_hex = declared_hash_hex

		self.written_bytes_hash = None
		self.written_bytes_len = None

		self.fbuf = None


	def write_journal(self, data):
		self.chunk_instance.chunk_array.upload_instance.write_journal(
			data | {
				'tstamp':      unix_now(),
				'chunk_index': self.chunk_instance.chunk_index,
			}
		)

	def add_bytes(self, tgt_bytes):
		self.written_bytes_len += len(tgt_bytes)
		if self.written_bytes_len > self.chunk_size:
			msg = (
				f'Chunk size of len {self.written_bytes_len} '
				f'exceeds the declared chunk size of {self.chunk_size}'
			)

			self.write_journal({
				'okay_mate': False,
				'descr':     msg,
			})

			raise WaferDisagrees(msg)

		self.written_bytes_hash.update(tgt_bytes)
		self.fbuf.write(tgt_bytes)


	def __enter__(self):
		self.written_bytes_hash = hashlib.sha256()
		self.written_bytes_len = 0

		self.chunk_fpath.unlink(missing_ok=True)

		self.fbuf = open(self.chunk_fpath, 'wb')
		self.fbuf.write(
			bytes.fromhex(self.declared_hash_hex)
		)

		return self.add_bytes

	def __exit__(self, e_type, e_val, e_trace):
		try:
			self.fbuf.close()
		except:
			pass

		self.chunk_instance.promise_fpath.unlink(missing_ok=True)

		if e_type:
			self.chunk_fpath.unlink(missing_ok=True)
			self.write_journal({
				'okay_mate': False,
				'descr':     str_exception(e_val),
			})
			return

		if self.written_bytes_hash.hexdigest() != self.declared_hash_hex:
			self.chunk_fpath.unlink(missing_ok=True)
			msg = 'FATAL: Hash mismatch'

			self.write_journal({
				'okay_mate': False,
				'descr':     msg,
			})

			raise WaferDisagrees(msg)

		self.write_journal({
			'okay_mate': True,
			'descr':     f'Wrote {self.written_bytes_len}',
		})



class WaferFileUploadChunkInstance(NamedPrint):
	def __init__(self, chunk_array, chunk_index):
		self.chunk_array = chunk_array
		self.chunk_index = int(chunk_index)
		self.chunk_fpath = self.chunk_array.chunks_dir / str(self.chunk_index)
		self.promise_fpath = self.chunk_fpath.with_suffix('.promise')

		self._is_alright = None
		self._file_exists = None
		self._hash_matches = None
		self._was_promised = None


	@property
	def file_exists(self):
		if self._file_exists != None:
			return self._file_exists

		self._file_exists = self.chunk_fpath.is_file()

		return self._file_exists

	@property
	def hash_matches(self):
		if self._hash_matches != None:
			return self._hash_matches

		if not self.file_exists:
			self._hash_matches = False
			return self._hash_matches

		with open(self.chunk_fpath, 'rb') as fbuf:
			if len(declared_hash := fbuf.read(32)) != 32:
				self._hash_matches = False
				return self._hash_matches

			written_hash = hashlib.sha256()

			while (chunk := fbuf.read(8192)):
				written_hash.update(chunk)

			if written_hash.digest() == declared_hash:
				self._hash_matches = True

		return self._hash_matches

	@property
	def is_alright(self):
		if self._is_alright != None:
			return self._is_alright

		self._is_alright = self.hash_matches

		return self._is_alright

	@property
	def was_promised(self):
		if self._was_promised != None:
			return self._was_promised

		self._was_promised = self.promise_fpath.is_file()

		return self._was_promised


	def promise(self):
		self.promise_fpath.touch()

	def write(self, declared_hash_hex):
		self._is_alright = None
		self._file_exists = None
		self._hash_matches = None

		return WaferFileUploadChunkWriter(
			self,
			declared_hash_hex,
		)

	def drop(self):
		self._is_alright = None
		self._file_exists = None
		self._hash_matches = None
		self._was_promised = None

		self.chunk_fpath.unlink(missing_ok=True)
		self.promise_fpath.unlink(missing_ok=True)


	@contextlib.contextmanager
	def real_fbuf(self):
		fbuf = open(self.chunk_fpath, 'rb')
		fbuf.read(32)

		try:
			yield fbuf
		finally:
			fbuf.close()



class WaferFileUploadChunkArray(NamedPrint):
	DEFAULT_LOCK_TIMEOUT_S = 6.9

	def __init__(self, upload_instance, chunks_dir, chunk_size, chunk_amount):
		self.upload_instance = upload_instance

		self.chunks_dir = chunks_dir
		self.chunk_size = chunk_size
		self.chunk_amount = chunk_amount

		self.lock_fpath = self.chunks_dir.parent / 'elock.pillock'


	# RELATIVELY USELESS
	def calc_resume_chunk(self):
		present_chunk_amount = len(list(
			i for i in self.chunks_dir.glob('*')
			if (i.suffix != '.promise')
		))

		# No chunks present - resume from beginning
		if not present_chunk_amount:
			return WaferFileUploadChunkInstance(
				self, 0
			)

		# Some amount of chunks present.
		# Check the last one and see if it's alright.
		# If not - resume from it
		chunk_instance = WaferFileUploadChunkInstance(
			self,
			present_chunk_amount - 1
		)
		if not chunk_instance.is_alright:
			return chunk_instance

		# Last chunk is alright - check if max chunks reached.
		# If so - nothing to resume from
		if self.chunk_amount == present_chunk_amount:
			return None

		# Otherwise - resume from next (not yet existing) chunk
		return WaferFileUploadChunkInstance(
			self,
			present_chunk_amount,
		)

	def calc_missing_chunks(self, limit=1337):
		missing_chunks = []

		for chunk_idx in range(self.chunk_amount):
			chunk_instance = WaferFileUploadChunkInstance(
				self,
				chunk_idx,
			)

			if not chunk_instance.file_exists and not chunk_instance.was_promised:
				missing_chunks.append(chunk_instance)

			if len(missing_chunks) > limit:
				break

		return missing_chunks

	def calc_broken_chunks(self, limit=1337):
		broken_chunks = []

		for chunk_idx in range(self.chunk_amount):
			chunk_instance = WaferFileUploadChunkInstance(
				self,
				chunk_idx,
			)

			if not chunk_instance.is_alright:
				broken_chunks.append(chunk_instance)

			if len(broken_chunks) > limit:
				break

		return broken_chunks

	def drop_broken_chunks(self):
		for chunk_idx in range(self.chunk_amount):
			chunk_instance = WaferFileUploadChunkInstance(
				self,
				chunk_idx,
			)

			if not chunk_instance.is_alright:
				chunk_instance.drop()


	def place(self, chunk_index, declared_hash_hex):
		if chunk_index > (self.chunk_amount - 1):
			raise WaferDisagrees(
				f'Chunk with index {chunk_index} '
				f'is outside of declared bounds {self.chunk_amount}'
			)

		if self.count_retries() > self.upload_instance.info_data['max_retries']:
			raise WaferDisagrees(
				'A single chunk has exceeded maximum allowed amount of retries'
			)

		chunk_instance = WaferFileUploadChunkInstance(
			self,
			chunk_index,
		)

		if chunk_instance.file_exists:
			raise WaferDisagrees(
				f'Chunk at index {chunk_index} already exists. '
				'It can only be modified. NOT created'
			)

		return chunk_instance.write(declared_hash_hex)

	def collapse_into(self, fpath):
		present_chunk_amount = len(tuple(
			i for i in self.chunks_dir.glob('*')
			if (i.suffix != '.promise')
		))

		if present_chunk_amount != self.chunk_amount:
			raise WaferDisagrees(
				'Upload is unfinished OR fucked: '
				f'Present chunk amount: {present_chunk_amount}, '
				f'declared chunk amount: {self.chunk_amount}'
			)

		fpath.unlink(missing_ok=True)

		with open(fpath, 'wb') as fbuf:
			for chunk_idx in range(self.chunk_amount):
				chunk_instance = WaferFileUploadChunkInstance(
					self,
					chunk_idx
				)

				if not chunk_instance.is_alright:
					raise WaferDisagrees(
						f'Cannot collapse: Faulty chunk at index {chunk_idx}'
					)

				chunk_instance.promise_fpath.unlink(missing_ok=True)

				with chunk_instance.real_fbuf() as chunk_fbuf:
					while (chunk := chunk_fbuf.read(8192)):
						fbuf.write(chunk)

	def count_retries(self):
		with self.upload_instance.edit_db(False) as dba:
			return dba.count_retries() or 0


	def lock(self, timeout=None):
		return file_lock(
			self.lock_fpath,
			timeout or self.DEFAULT_LOCK_TIMEOUT_S
		)



class WaferFileUploadInstance(NamedPrint):
	def __init__(self, upsys, upload_id, clocked_db=None):
		self.upsys = upsys
		self.upload_id = str(upload_id)

		self.clocked_db = clocked_db

		self.root_dir = self.upsys.uploads_dir / self.upload_id
		self.db_fpath = self.root_dir / 'upload_info.wafer'

		self._chunks_dir = None
		self._info_fpath = None

		self._info_data = None

		self._chunk_size = None
		self._chunk_amount = None
		self._allocated_tstamp = None

		self._chunk_array = None

	@property
	def chunks_dir(self):
		if self._chunks_dir != None:
			return self._chunks_dir

		self._chunks_dir = self.root_dir / 'chunks'

		self._chunks_dir.mkdir(exist_ok=True)

		return self._chunks_dir

	@property
	def info_data(self):
		if self._info_data != None:
			return self._info_data

		with self.edit_db(False) as dba:
			self._info_data = dba.list_params()

		return self._info_data

	@property
	def chunk_size(self):
		if self._chunk_size != None:
			return self._chunk_size

		self._chunk_size = self.info_data['chunk_size']

		return self._chunk_size

	@property
	def chunk_amount(self):
		if self._chunk_amount != None:
			return self._chunk_amount

		self._chunk_amount = self.info_data['chunk_amount']

		return self._chunk_amount

	@property
	def chunk_array(self):
		if self._chunk_array:
			return self._chunk_array

		self._chunk_array = WaferFileUploadChunkArray(
			self,
			self.chunks_dir,
			self.chunk_size,
			self.chunk_amount,
		)

		return self._chunk_array

	@property
	def allocated_tstamp(self):
		if self._allocated_tstamp != None:
			return self._allocated_tstamp

		self._allocated_tstamp = self.info_data['allocated_tstamp']

		return self._allocated_tstamp


	def write_journal(self, data):
		try:
			with self.edit_db(True) as dba:
				dba.write_journal(data)
		except Exception as e:
			self.nprint('Failed to write journal record:')
			print_exception_framed(e)

	@contextlib.contextmanager
	def edit_db(self, auto_commit=True):
		if self.clocked_db:
			with self.clocked_db.con(self.db_fpath, auto_commit) as dbcon:
				with DBAUploadInstance(dbcon) as dba:
					yield dba
		else:
			with BasicDBConnection(self.db_fpath) as dbcon:
				with DBAUploadInstance(dbcon) as dba:
					yield dba

					if auto_commit:
						dbcon.commit()



class WaferChunkedUploads(NamedPrint):
	MIN_CHUNK_SIZE_B = 8192
	DEFAULT_CHUNK_SIZE_MB = (1024**2) * 10
	DEFAULT_MAX_RETRIES = 69

	def __init__(self, uploads_dir, clocked_db=None):
		self.uploads_dir = uploads_dir
		self.clocked_db = clocked_db

	def alloc(self, file_size, chunk_size=None):
		for i in range(500):
			upload_instance = WaferFileUploadInstance(
				self,
				uuid.uuid4(),
				clocked_db=self.clocked_db
			)
			if not upload_instance.root_dir.is_dir():
				upload_instance.root_dir.mkdir()
				break
		else:
			self.nprint(
				'FATAL GLOBAL SYS FAIL: '
				'Failed to generate random dir name for a file upload'
			)
			return None

		DBAUploadInstance.spawn(upload_instance.root_dir)

		with upload_instance.edit_db(True) as dba:
			chunk_size = int(
				chunk_size or self.DEFAULT_CHUNK_SIZE_MB
			)

			dba.apply_params({
				'chunk_size': max(
					chunk_size,

					# Has to be any positive int
					self.MIN_CHUNK_SIZE_B
				),
				'chunk_amount': max(
					math.ceil(
						file_size / chunk_size
					),

					# Make sure it's not negative
					1
				),
				'allocated_tstamp': unix_now(),
				'max_retries':      self.DEFAULT_MAX_RETRIES,
				'declared_fsize':   file_size,
			})

		return upload_instance

	def retrieve(self, upload_id):
		upload_instance = WaferFileUploadInstance(
			self,
			upload_id,
			clocked_db=self.clocked_db
		)

		if upload_instance.root_dir.is_dir():
			return upload_instance
		else:
			return None





