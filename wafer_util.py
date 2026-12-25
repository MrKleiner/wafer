import datetime
import os
import sys
import contextlib
import time

from .jag.jag_util import (
	print_exception_framed,
	FasterTimerSched,
	NamedPrint,
	TDict,
)

try:
	import msvcrt
except ImportError:
	msvcrt = None

try:
	import fcntl
except ImportError:
	fcntl = None



S_MINUTE = 60
S_HOUR =  S_MINUTE * 60
S_DAY =   S_HOUR * 24
S_WEEK =  S_DAY * 7
S_MONTH = S_DAY * 30
S_YEAR =  S_DAY * 365

S_2DAYS = S_DAY * 2
S_3DAYS = S_DAY * 3
S_4DAYS = S_DAY * 4
S_5DAYS = S_DAY * 5

S_2MINUTES = S_MINUTE * 2
S_3MINUTES = S_MINUTE * 3
S_4MINUTES = S_MINUTE * 4
S_5MINUTES = S_MINUTE * 5



def unix_now():
	return int(
		datetime.datetime.now().timestamp()
	)



@contextlib.contextmanager
def file_lock(path, timeout=None):
	lock_file = open(path, 'a+b')
	acquired = False
	deadline = None if (timeout is None) else (time.monotonic() + timeout)

	try:
		if sys.platform == 'win32':
			lock_file.seek(0, os.SEEK_END)

			if lock_file.tell() == 0:
				lock_file.write(b'\0')
				lock_file.flush()

		while True:
			try:
				if sys.platform == 'win32':
					lock_file.seek(0)
					msvcrt.locking(
						lock_file.fileno(),
						msvcrt.LK_NBLCK,
						1
					)
				else:
					fcntl.flock(
						lock_file.fileno(),
						fcntl.LOCK_EX | fcntl.LOCK_NB
					)

				acquired = True
				break

			except OSError:
				if deadline is not None and time.monotonic() >= deadline:
					raise TimeoutError(
						f'Could not acquire lock: {path}'
					)

				time.sleep(
					0.05 if deadline is None
					else min(0.05, max(0, deadline - time.monotonic()))
				)

		yield

	finally:
		try:
			if acquired:
				if sys.platform == 'win32':
					lock_file.seek(0)
					msvcrt.locking(
						lock_file.fileno(),
						msvcrt.LK_UNLCK,
						1
					)
				else:
					fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
		finally:
			lock_file.close()


