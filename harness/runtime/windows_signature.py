# harness/runtime/windows_signature.py
# Purpose: Checks a Windows program's Authenticode signature, as macOS's codesign checks a Mac
#   app's: Windows' own WinVerifyTrust (the generic verify policy: the file's hash matches its
#   signature, and the signing certificate is good for code signing and chains to a root this
#   PC trusts), then names who signed it, from the certificate that signature was made with.
#   Nothing is asked of PowerShell or any other program: the decision is made here, in this
#   process, through wintrust.dll and crypt32.dll.
# Used by: harness.runtime.toolchain_install (Google Chrome on Windows: the installed chrome.exe
#   and the installer before it runs), tests/native_runtime/test_windows_chrome.py.
#
# Revocation is not checked (WTD_REVOKE_NONE): a revocation check needs the network and stops
# when it is offline, and a Mac's codesign --verify does not check it either. A signature whose
# certificate has expired still verifies when it was timestamped while the certificate was good,
# as Windows itself accepts it when it runs the program.

from __future__ import annotations

import ctypes
import os
import sys
from dataclasses import dataclass

# WinVerifyTrust's generic verify policy (WINTRUST_ACTION_GENERIC_VERIFY_V2).
_GENERIC_VERIFY_V2 = (0x00AAC56B, 0xCD44, 0x11D0, (0x8C, 0xC2, 0x00, 0xC0, 0x4F, 0xC2, 0x95, 0xEE))
_WTD_UI_NONE, _WTD_REVOKE_NONE, _WTD_CHOICE_FILE = 2, 0, 1
_WTD_STATEACTION_VERIFY, _WTD_STATEACTION_CLOSE = 1, 2
# No URL is fetched while it checks (the certificates must be on this PC or in the signature).
_WTD_CACHE_ONLY_URL_RETRIEVAL = 0x1000
_CERT_NAME_ATTR_TYPE = 3
_OID_COMMON_NAME, _OID_ORGANIZATION = b"2.5.4.3", b"2.5.4.10"
# What WinVerifyTrust answers for a file with no signature at all.
TRUST_E_NOSIGNATURE = 0x800B0100


class SignatureError(Exception):
    """A file whose signature Windows does not accept, or that could not be checked."""


# Who signed a file: its signing certificate's subject common name and organization.
@dataclass(frozen=True)
class Signer:
    common_name: str
    organization: str


class _GUID(ctypes.Structure):
    _fields_ = [("Data1", ctypes.c_uint32), ("Data2", ctypes.c_uint16),
                ("Data3", ctypes.c_uint16), ("Data4", ctypes.c_ubyte * 8)]


class _FILE_INFO(ctypes.Structure):
    _fields_ = [("cbStruct", ctypes.c_uint32), ("pcwszFilePath", ctypes.c_wchar_p),
                ("hFile", ctypes.c_void_p), ("pgKnownSubject", ctypes.c_void_p)]


class _TRUST_DATA(ctypes.Structure):
    _fields_ = [("cbStruct", ctypes.c_uint32), ("pPolicyCallbackData", ctypes.c_void_p),
                ("pSIPClientData", ctypes.c_void_p), ("dwUIChoice", ctypes.c_uint32),
                ("fdwRevocationChecks", ctypes.c_uint32), ("dwUnionChoice", ctypes.c_uint32),
                ("pFile", ctypes.POINTER(_FILE_INFO)), ("dwStateAction", ctypes.c_uint32),
                ("hWVTStateData", ctypes.c_void_p), ("pwszURLReference", ctypes.c_wchar_p),
                ("dwProvFlags", ctypes.c_uint32), ("dwUIContext", ctypes.c_uint32),
                ("pSignatureSettings", ctypes.c_void_p)]


# CRYPT_PROVIDER_CERT's first two fields: its size and the certificate (CERT_CONTEXT *).
class _PROVIDER_CERT(ctypes.Structure):
    _fields_ = [("cbStruct", ctypes.c_uint32), ("pCert", ctypes.c_void_p)]


_LIBS: dict = {}


# Returns: (wintrust, crypt32) with the functions used here declared.
def _libs():
    if not _LIBS:
        wt = ctypes.WinDLL("wintrust", use_last_error=True)
        c32 = ctypes.WinDLL("crypt32", use_last_error=True)
        wt.WinVerifyTrust.restype = ctypes.c_long
        wt.WinVerifyTrust.argtypes = [ctypes.c_void_p, ctypes.POINTER(_GUID),
                                      ctypes.POINTER(_TRUST_DATA)]
        wt.WTHelperProvDataFromStateData.restype = ctypes.c_void_p
        wt.WTHelperProvDataFromStateData.argtypes = [ctypes.c_void_p]
        wt.WTHelperGetProvSignerFromChain.restype = ctypes.c_void_p
        wt.WTHelperGetProvSignerFromChain.argtypes = [ctypes.c_void_p, ctypes.c_uint32,
                                                      ctypes.c_int, ctypes.c_uint32]
        wt.WTHelperGetProvCertFromChain.restype = ctypes.POINTER(_PROVIDER_CERT)
        wt.WTHelperGetProvCertFromChain.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        c32.CertGetNameStringW.restype = ctypes.c_uint32
        c32.CertGetNameStringW.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32,
                                           ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_uint32]
        _LIBS.update(wintrust=wt, crypt32=c32)
    return _LIBS["wintrust"], _LIBS["crypt32"]


# Returns: The attribute ``oid`` (an X.500 OID, bytes) of the subject of certificate ``cert``
#   (a CERT_CONTEXT *), "" when it has none.
def _subject(crypt32, cert: int, oid: bytes) -> str:
    want = ctypes.c_char_p(oid)
    n = crypt32.CertGetNameStringW(cert, _CERT_NAME_ATTR_TYPE, 0, ctypes.cast(want, ctypes.c_void_p),
                                   None, 0)
    buf = ctypes.create_unicode_buffer(max(n, 1))
    crypt32.CertGetNameStringW(cert, _CERT_NAME_ATTR_TYPE, 0, ctypes.cast(want, ctypes.c_void_p),
                               buf, n)
    return buf.value


# Returns: Who signed the file at ``path`` (Signer), once Windows accepts its Authenticode
#   signature (WinVerifyTrust's generic verify policy, no window, no revocation check, no URL
#   fetched): the subject of the certificate its first signature was made with.
# Errors: SignatureError when it is not on Windows, the file is missing, has no signature, or
#   Windows does not accept it (each with Windows' own code).
def signer(path: str | os.PathLike) -> Signer:
    if sys.platform != "win32":
        raise SignatureError("Authenticode signatures are checked on Windows only")
    full = os.path.abspath(os.fspath(path))
    if not os.path.isfile(full):
        raise SignatureError(f"{full} is not a file")
    wintrust, crypt32 = _libs()
    a, b, c, d = _GENERIC_VERIFY_V2
    action = _GUID(a, b, c, (ctypes.c_ubyte * 8)(*d))
    info = _FILE_INFO(ctypes.sizeof(_FILE_INFO), full, None, None)
    data = _TRUST_DATA(cbStruct=ctypes.sizeof(_TRUST_DATA), dwUIChoice=_WTD_UI_NONE,
                       fdwRevocationChecks=_WTD_REVOKE_NONE, dwUnionChoice=_WTD_CHOICE_FILE,
                       pFile=ctypes.pointer(info), dwStateAction=_WTD_STATEACTION_VERIFY,
                       dwProvFlags=_WTD_CACHE_ONLY_URL_RETRIEVAL)
    status = wintrust.WinVerifyTrust(None, ctypes.byref(action), ctypes.byref(data))
    try:
        if status != 0:
            code = status & 0xFFFFFFFF
            if code == TRUST_E_NOSIGNATURE:
                raise SignatureError(f"{os.path.basename(full)} has no signature")
            raise SignatureError(f"Windows does not accept the signature of "
                                 f"{os.path.basename(full)} (0x{code:08X})")
        prov = wintrust.WTHelperProvDataFromStateData(data.hWVTStateData)
        sgnr = wintrust.WTHelperGetProvSignerFromChain(prov, 0, 0, 0) if prov else None
        cert = wintrust.WTHelperGetProvCertFromChain(sgnr, 0) if sgnr else None
        if not cert or not cert.contents.pCert:
            raise SignatureError(f"the signer of {os.path.basename(full)} could not be read")
        pcert = cert.contents.pCert
        return Signer(_subject(crypt32, pcert, _OID_COMMON_NAME),
                      _subject(crypt32, pcert, _OID_ORGANIZATION))
    finally:
        data.dwStateAction = _WTD_STATEACTION_CLOSE
        wintrust.WinVerifyTrust(None, ctypes.byref(action), ctypes.byref(data))


# Returns: The file version a Windows program's version resource gives (its VS_FIXEDFILEINFO,
#   "159.0.8154.112"), "" when it has none or it cannot be read (off Windows too).
def file_version(path: str | os.PathLike) -> str:
    if sys.platform != "win32":
        return ""
    version = ctypes.WinDLL("version", use_last_error=True)
    version.GetFileVersionInfoSizeW.restype = ctypes.c_uint32
    version.GetFileVersionInfoSizeW.argtypes = [ctypes.c_wchar_p, ctypes.c_void_p]
    version.GetFileVersionInfoW.restype = ctypes.c_int
    version.GetFileVersionInfoW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32,
                                            ctypes.c_void_p]
    version.VerQueryValueW.restype = ctypes.c_int
    version.VerQueryValueW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p,
                                       ctypes.POINTER(ctypes.c_void_p),
                                       ctypes.POINTER(ctypes.c_uint32)]
    full = os.path.abspath(os.fspath(path))
    size = version.GetFileVersionInfoSizeW(full, None)
    if not size:
        return ""
    buf = ctypes.create_string_buffer(size)
    if not version.GetFileVersionInfoW(full, 0, size, buf):
        return ""
    info, n = ctypes.c_void_p(), ctypes.c_uint32()
    if not version.VerQueryValueW(buf, "\\", ctypes.byref(info), ctypes.byref(n)) \
            or n.value < 52 or not info.value:
        return ""
    # VS_FIXEDFILEINFO: a signature, a struct version, then the file version's two halves.
    sig, _struct, ms, ls = (ctypes.c_uint32 * 4).from_address(info.value)
    if sig != 0xFEEF04BD:
        return ""
    return f"{ms >> 16}.{ms & 0xFFFF}.{ls >> 16}.{ls & 0xFFFF}"


# Checks that Windows accepts the signature of ``path`` and that its signer's common name and
#   organization are both ``name`` (a pin of config/toolchains.yaml, "Google LLC").
# Errors: SignatureError naming what failed.
def require(path: str | os.PathLike, name: str) -> None:
    if not name:
        raise SignatureError("no signer is pinned")
    got = signer(path)
    if (got.common_name, got.organization) != (name, name):
        raise SignatureError(f"{os.path.basename(os.fspath(path))} is signed by "
                             f"{got.common_name or 'no name'} ({got.organization or 'no organization'}), "
                             f"not {name}")
