"""One isolated, lazily opened CANape DLL connection per export batch."""
import ctypes as c
from ctypes import wintypes as wt
from contextlib import contextmanager
import multiprocessing
from pathlib import Path

import environment_config as env

H = c.c_void_p
U = c.c_uint32
B = c.c_bool
S = c.c_char_p
SIGNATURES = {
    'Asap3Init5': (B, c.POINTER(H), U, S, U, U, B, B, B, B),
    'Asap3GetLastError': (c.c_ushort, H),
    'Asap3GetProjectDirectory': (B, H, c.POINTER(c.c_char), c.POINTER(U)),
    'Asap3GetMeasurementState': (B, H, c.POINTER(c.c_int)),
    'Asap3ExecuteScript': (B, H, c.c_ushort, B, S),
    'Asap3Exit2': (B, H, B),
}


def bind(lib, signatures):
    for name, (result, *args) in signatures.items():
        func = getattr(lib, name)
        func.restype, func.argtypes = result, args


@contextmanager
def mutex():
    kernel = c.WinDLL('kernel32', use_last_error=True)
    bind(kernel, {
        'CreateMutexW': (H, H, wt.BOOL, wt.LPCWSTR),
        'WaitForSingleObject': (wt.DWORD, H, wt.DWORD),
        'ReleaseMutex': (wt.BOOL, H),
        'CloseHandle': (wt.BOOL, H),
    })
    lock = kernel.CreateMutexW(None, False, r'Local\QTAutoAdder.Asap3Session')
    if not lock:
        raise c.WinError(c.get_last_error())
    try:
        status = kernel.WaitForSingleObject(lock, 0)
        if status == 0x80:  # WAIT_ABANDONED grants ownership, but state is unknown.
            kernel.ReleaseMutex(lock)
            raise RuntimeError('上次 ASAP3 会话异常中止，请确认 CANape 状态')
        if status != 0:
            raise RuntimeError('ASAP3 正忙，请等待其他任务结束')
        try:
            yield
        finally:
            kernel.ReleaseMutex(lock)
    finally:
        kernel.CloseHandle(lock)


def ansi(path):
    value = str(path)
    encoded = value.encode('mbcs')
    if encoded.decode('mbcs') != value:
        raise ValueError('CANape 无法表示路径：'+value)
    return encoded


@contextmanager
def connected(dll, project):
    handle = H()

    def call(name, *args):
        if not getattr(dll, name)(*args):
            code = dll.Asap3GetLastError(handle)
            raise RuntimeError(f'{name} error={code}；请检查 ASAP3 Active、授权和设置弹窗，不自动重试')

    def request(script):
        buf = c.create_string_buffer(4096)
        size, state = U(len(buf)), c.c_int(-1)
        call('Asap3GetProjectDirectory', handle, buf, c.byref(size))
        call('Asap3GetMeasurementState', handle, c.byref(state))
        actual = Path(buf.value.decode('mbcs'))
        info = f'ConnectedProjectDirectory={actual}\nMeasurementState={state.value}\n'
        if not actual.is_absolute() or actual.resolve() != project:
            raise RuntimeError(f'Connected CANape project mismatch: {actual} != {project}')
        if state.value != 0:
            raise RuntimeError('CANape 非空闲，已停止提交：'+info)
        if script is not None:
            call('Asap3ExecuteScript', handle, 65535, True, ansi(script))
        return info

    call('Asap3Init5', c.byref(handle), 20000, ansi(project), 256, 256, True, False, False, True)
    try:
        yield request
    finally:
        call('Asap3Exit2', handle, False)  # Disconnect only. Never close CANape.


def worker(pipe, api, project):
    # Keep native crashes and hangs outside the CLI/GUI process.
    with pipe:
        try:
            with mutex():
                dll = c.WinDLL(str(api))
                bind(dll, SIGNATURES)
                with connected(dll, project) as request:
                    while True:
                        op, script = pipe.recv()
                        if op == 'close':
                            break
                        pipe.send((True, request(script)))
            pipe.send((True, 'closed'))
        except EOFError:
            return
        except Exception as error:
            pipe.send((False, str(error)))


class Session:
    def __init__(self):
        self.proc = None
        self.pipe = None
        self.failed = False
        self.settings = env.load()

    def __enter__(self):
        return self

    def start(self, project):
        api = env.resolve_api(self.settings)
        if not project.is_dir():
            raise ValueError('CANape 工程目录不存在')
        self.project = project
        ctx = multiprocessing.get_context('spawn')
        self.pipe, child = ctx.Pipe()
        proc = ctx.Process(target=worker, args=(child, api, project), daemon=True)
        try:
            proc.start()
            self.proc = proc
        finally:
            child.close()

    def exchange(self, op, script=None, timeout=55):
        self.pipe.send((op, script))
        if not self.pipe.poll(timeout):
            raise RuntimeError('ASAP3 超时，检查 ASAP3 Active；不自动重试')
        ok, text = self.pipe.recv()
        if not ok:
            raise RuntimeError(text)
        return text

    def probe(self, project, log, script):
        try:
            if self.failed:
                raise RuntimeError('本会话已中止')
            if script is not None:
                if not self.proc or script != log.parent/'render.cns' or not script.is_file() or script.is_symlink():
                    raise RuntimeError('未预检或脚本路径异常')
            if not self.proc:
                self.start(project)
            if self.project != project:
                raise RuntimeError('一个会话不能切换工程')
            text = self.exchange('check' if script is None else 'submit', script)
            log.write_text('transport=dll\n'+text, encoding='utf-8')
            return text
        except Exception as exc:
            self.failed = True
            try:
                log.write_text('transport=dll\n'+str(exc), encoding='utf-8')
            except OSError:
                pass
            raise RuntimeError(f'ASAP3: {exc} ({log})') from exc

    def __exit__(self, kind, exc, tb):
        try:
            if self.proc and not self.failed:
                self.exchange('close', timeout=10)
        except (OSError, EOFError, RuntimeError) as error:
            if exc is None:
                raise RuntimeError(f'ASAP3 断开状态不确定：{error}') from error
        finally:
            if self.pipe:
                self.pipe.close()
            if self.proc:
                self.proc.join(3)
                if self.proc.is_alive():
                    self.proc.terminate()
                    self.proc.join(3)
                if not self.proc.is_alive():
                    self.proc.close()
