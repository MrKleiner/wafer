import hashlib
import contextlib
import os
import stat

from pathlib import PurePosixPath, Path

from .wafer_util import *




class WFSFilePreview(NamedPrint):
	def __init__(self, wfs_path):
		self.wfs_path = wfs_path

		self._dir_path = None
		self._dir_name = None

		self._use_real = None


	@property
	def dir_name(self):
		if self._dir_name != None:
			return self._dir_name

		self._dir_name = (
			hashlib.sha256(
				str(self.wfs_path.wfs_relpath.name)
				.encode()
			)
			.hexdigest()
		)

		return self._dir_name

	@property
	def dir_path(self):
		if self._dir_path != None:
			return self._dir_path

		# Bootleg buckets...
		# Better than nothing...
		self._dir_path = Path(
			self.wfs_path.wfs.previews_dir,
			hashlib.sha256(
				str(self.wfs_path.wfs_relpath.parent)
				.encode()
			)
			.hexdigest(),
			self.dir_name
		)

		return self._dir_path


	@property
	def use_real(self):
		if self._use_real != None:
			return self._use_real

		self._use_real = (self.dir_path / 'use_real').exists()

		return self._use_real

	@use_real.setter
	def use_real(self, state):
		state = bool(state)
		fpath = self.dir_path / 'use_real'

		if state == self._use_real:
			return

		if state and self.dir_path.exists():
			fpath.touch(exist_ok=True)
		
		if not state:
			fpath.unlink(missing_ok=True)

		self._use_real = state


	# Separated and hardcoded,
	# because high can point back to the real file
	# (useful for mp4 videos, font files, etc...)
	# Under no circumstances should the original file path
	# be treated as a writeable preview path...

	@contextlib.contextmanager
	def open_r(self, preview_type):
		fpath = None

		if preview_type == 'low':
			fpath = self.dir_path / 'low'

		if preview_type == 'high':
			if self.use_real:
				if not self.wfs_path.is_file:
					yield None
					return

				with self.wfs_path.open_r() as fbuf:
					yield fbuf

				return
			else:
				fpath = self.dir_path / 'high'

				if not fpath or not fpath.exists():
					yield None
					return

				with open(fpath, 'rb') as buf:
					yield buf
					return

		yield None

	@contextlib.contextmanager
	def open_w(self, preview_type, wipe=True):
		if preview_type == 'low':
			fpath = self.dir_path / 'low'

		if preview_type == 'high':
			fpath = self.dir_path / 'high'

		if not fpath:
			yield None
			return

		self.dir_path.mkdir(exist_ok=True, parents=True)

		if wipe:
			fpath.unlink(missing_ok=True)

		with open(fpath, 'wb+') as buf:
			yield buf
			return



class WFSPath(NamedPrint):
	"""
		│ Declared root : /pootis/2fort
		│ Query         : /medic/dispenser/sandwich.mp4

		│                wfs_abspath ─► pathlib.Path(wfs_abspath).resolve() ─► os_abspath
		│                     ▲
		│ ┌───────────────────┴────────────────────┐
		│ /pootis/2fort/medic/dispenser/sandwich.mp4
		│ └─────┬─────┘└─────────────┬─────────────┘
		│       ▼                    ▼
		│  wfs.root_dir         wfs_relpath
		│ 

		│ .os_abspath is .wfs_abspath, but resolved/digged via OS sys calls.
		│ So, if whatever file .wfs_abspath points to is a symlink - 
		│ .os_abspath will point to the SOURCE of that symlink.

		│ .tgt_abspath is the "decided" absolute path:
		│ If symlinks feature is ENABLED , then .tgt_abspath will point to .wfs_abspath
		│ If symlinks feature is DISABLED, then .tgt_abspath will point to .os_abspath

		│ BECAUSE:
		│ If symlinks are ENABLED, then they should be "used".
		│ Fully resolving symlinks and operating on resulting paths at all times
		│ ever so slightly defeats the purpose of having symlinks.
		│ 
		│ If symlinks are DISABLED, then checking whether the "query"
		│ is within the declared root dir becomes a lot simpler and reliable.

		│ .okay_mate simply indicates whether this path "makes sense"
	"""

	def __init__(self, wfs, query):
		self.wfs = wfs
		self.query = query

		self._os_abspath = False

		self._wfs_relpath = False
		self._wfs_abspath = False

		self._tgt_abspath = False

		self._okay_mate = None

		self._stat = False

		self._exists = None
		self._is_dir = None
		self._is_file = None

		self._preview = False


	@property
	def wfs_relpath(self):
		if self._wfs_relpath != False:
			return self._wfs_relpath

		try:
			self._wfs_relpath = PurePosixPath(
				Path(
					os.path.relpath(
						os.path.normpath(
							'/' + str(self.query).strip('/')
						),
						'/'
					)
				)
			)
		except:
			self._wfs_relpath = None

		return self._wfs_relpath

	@property
	def wfs_abspath(self):
		if self._wfs_abspath != False:
			return self._wfs_abspath

		try:
			self._wfs_abspath = self.wfs.root_dir / self.wfs_relpath
		except:
			self._wfs_abspath = None

		return self._wfs_abspath

	@property
	def os_abspath(self):
		if self._os_abspath != False:
			return self._os_abspath

		try:
			self._os_abspath = (self.wfs.root_dir / self.wfs_relpath).resolve(
				strict=True
			)
		except:
			self._os_abspath = None

		return self._os_abspath

	@property
	def tgt_abspath(self):
		if self._tgt_abspath != False:
			return self._tgt_abspath

		self._tgt_abspath = (
			self.wfs_abspath if self.wfs.allow_symlinks else self.os_abspath
		)

		return self._tgt_abspath

	@property
	def okay_mate(self):
		if self._okay_mate != None:
			return self._okay_mate

		self._okay_mate = (
			self.tgt_abspath
			and
			self.tgt_abspath.is_relative_to(self.wfs.root_dir)
		)

		return self._okay_mate


	@property
	def stat(self):
		if self._stat != False:
			return self._stat

		try:
			self._stat = self.tgt_abspath.stat() if self.okay_mate else None
		except:
			self._stat = None

		return self._stat

	@property
	def exists(self):
		if self._exists != None:
			return self._exists

		self._exists = (
			self.okay_mate
			and self.stat
			and (
				(
					stat.S_ISREG(self.stat.st_mode)
					if (not self.wfs.allow_symlinks) else True
				)
				or
				stat.S_ISDIR(self.stat.st_mode)
			)
		)

		return self._exists

	@property
	def is_dir(self):
		if self._is_dir != None:
			return self._is_dir

		self._is_dir = (
			self.exists
			and
			stat.S_ISDIR(self.stat.st_mode)
		)

		return self._is_dir

	@property
	def is_file(self):
		if self._is_file != None:
			return self._is_file

		self._is_file = (
			self.exists
			and not self.is_dir
		)

		return self._is_file


	@property
	def preview(self):
		if self._preview != False:
			return self._preview

		self._preview = (
			WFSFilePreview(self) if self.is_file else None
		)

		return self._preview


	def scandir(self):
		with os.scandir(self.tgt_abspath) as entries:
			for entry in entries:
				yield self.__class__(
					self.wfs,
					self.wfs_relpath / entry.name
				)


	@contextlib.contextmanager
	def open_r(self):
		if not self.is_file():
			yield None
			return

		with open(self.tgt_abspath, 'rb') as buf:
			yield buf

	@contextlib.contextmanager
	def open_w(self, wipe=False):
		if not self.is_file():
			yield None
			return

		if wipe:
			self.tgt_abspath.unlink(missing_ok=True)

		self.tgt_abspath.touch()
		with open(self.tgt_abspath, 'wb+') as buf:
			yield buf





class WaferFileSystem(NamedPrint):
	def __init__(self, root_dir, previews_dir, allow_symlinks=False):
		self.root_dir = Path(root_dir)
		self.previews_dir = Path(previews_dir)

		self.allow_symlinks = allow_symlinks

	def rel_query(self, query):
		return WFSPath(self, query)










