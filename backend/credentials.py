"""Windows Generic Credentials, isolated by the owning database path."""
import ctypes
import json
import sys
from ctypes import wintypes
from hashlib import sha256
from pathlib import Path


class VaultError(RuntimeError):
    pass


class Credential(ctypes.Structure):
    _fields_ = [
        ('Flags', wintypes.DWORD), ('Type', wintypes.DWORD), ('TargetName', wintypes.LPWSTR),
        ('Comment', wintypes.LPWSTR), ('LastWritten', wintypes.FILETIME),
        ('CredentialBlobSize', wintypes.DWORD), ('CredentialBlob', ctypes.POINTER(ctypes.c_ubyte)),
        ('Persist', wintypes.DWORD), ('AttributeCount', wintypes.DWORD),
        ('Attributes', ctypes.c_void_p), ('TargetAlias', wintypes.LPWSTR), ('UserName', wintypes.LPWSTR),
    ]


class WindowsVault:
    supported = sys.platform == 'win32'
    kind = 1  # CRED_TYPE_GENERIC

    def __init__(self, database):
        identity = str(Path(database).resolve()).casefold().encode('utf-8')
        self.prefix = 'FIPQuant/' + sha256(identity).hexdigest()[:24] + '/'
        if not self.supported:
            return
        self.api = ctypes.WinDLL('Advapi32', use_last_error=True)
        self.api.CredWriteW.argtypes = [ctypes.POINTER(Credential), wintypes.DWORD]
        self.api.CredReadW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                       ctypes.POINTER(ctypes.POINTER(Credential))]
        self.api.CredDeleteW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD]
        self.api.CredFree.argtypes = [ctypes.c_void_p]
        self.api.CredFree.restype = None

    def target(self, reference):
        if not self.supported:
            raise VaultError('当前环境不支持 Windows 凭据管理器。')
        return self.prefix + reference

    def write(self, reference, values):
        target = self.target(reference)
        blob = json.dumps(values, ensure_ascii=False).encode('utf-8')
        if len(blob) > 2560:
            raise VaultError('密钥和代理配置超过 Windows 凭据容量。')
        buffer = (ctypes.c_ubyte * len(blob)).from_buffer_copy(blob)
        credential = Credential(Type=self.kind, TargetName=target, CredentialBlobSize=len(blob),
                                CredentialBlob=buffer, Persist=2, UserName='FIP Quant')
        try:
            if not self.api.CredWriteW(ctypes.byref(credential), 0):
                raise VaultError(f'写入 Windows 凭据失败（{ctypes.get_last_error()}）。')
        finally:
            ctypes.memset(buffer, 0, len(blob))

    def read(self, reference):
        target = self.target(reference)
        pointer = ctypes.POINTER(Credential)()
        if not self.api.CredReadW(target, self.kind, 0, ctypes.byref(pointer)):
            code = ctypes.get_last_error()
            if code == 1168:
                return None
            raise VaultError(f'读取 Windows 凭据失败（{code}）。')
        try:
            record = pointer.contents
            return json.loads(ctypes.string_at(record.CredentialBlob, record.CredentialBlobSize))
        except (UnicodeError, ValueError):
            raise VaultError('Windows 凭据格式有误。') from None
        finally:
            self.api.CredFree(pointer)

    def remove(self, reference):
        target = self.target(reference)
        if not self.api.CredDeleteW(target, self.kind, 0) and ctypes.get_last_error() != 1168:
            raise VaultError(f'移除 Windows 凭据失败（{ctypes.get_last_error()}）。')
