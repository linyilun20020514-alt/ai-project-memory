"""Private directories for Windows, using only the system security APIs."""
import ctypes as c
from ctypes import wintypes as w
from functools import lru_cache
import os
import re
import stat as _stat

adv=c.WinDLL('advapi32',use_last_error=True)
kernel=c.WinDLL('kernel32',use_last_error=True)
ptr=c.c_void_p
ref=c.byref

# Explicit prototypes keep 64-bit handles, SIDs and pointers from being truncated.
adv.OpenProcessToken.argtypes=[w.HANDLE,w.DWORD,c.POINTER(w.HANDLE)]
adv.OpenProcessToken.restype=w.BOOL
adv.GetTokenInformation.argtypes=[w.HANDLE,c.c_int,c.c_void_p,w.DWORD,c.POINTER(w.DWORD)]
adv.GetTokenInformation.restype=w.BOOL
adv.ConvertSidToStringSidW.argtypes=[c.c_void_p,c.POINTER(w.LPWSTR)]
adv.ConvertSidToStringSidW.restype=w.BOOL
adv.ConvertStringSidToSidW.argtypes=[w.LPCWSTR,c.POINTER(c.c_void_p)]
adv.ConvertStringSidToSidW.restype=w.BOOL
adv.EqualSid.argtypes=[c.c_void_p,c.c_void_p]
adv.EqualSid.restype=w.BOOL
adv.IsValidSid.argtypes=[c.c_void_p]
adv.IsValidSid.restype=w.BOOL
adv.GetLengthSid.argtypes=[c.c_void_p]
adv.GetLengthSid.restype=w.DWORD
adv.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes=[
    w.LPCWSTR,w.DWORD,c.POINTER(c.c_void_p),c.POINTER(w.DWORD)]
adv.ConvertStringSecurityDescriptorToSecurityDescriptorW.restype=w.BOOL
adv.ConvertSecurityDescriptorToStringSecurityDescriptorW.argtypes=[
    c.c_void_p,w.DWORD,w.DWORD,c.POINTER(w.LPWSTR),c.POINTER(w.DWORD)]
adv.ConvertSecurityDescriptorToStringSecurityDescriptorW.restype=w.BOOL
adv.GetFileSecurityW.argtypes=[w.LPCWSTR,w.DWORD,c.c_void_p,w.DWORD,c.POINTER(w.DWORD)]
adv.GetFileSecurityW.restype=w.BOOL
kernel.CreateDirectoryW.argtypes=[w.LPCWSTR,c.c_void_p]
kernel.CreateDirectoryW.restype=w.BOOL
kernel.LocalFree.argtypes=[c.c_void_p]
kernel.LocalFree.restype=c.c_void_p
kernel.CloseHandle.argtypes=[w.HANDLE]
kernel.CloseHandle.restype=w.BOOL

ERROR_INSUFFICIENT_BUFFER=122
_REPARSE_ATTRIBUTE=0x400
_FULL_FILE=0x1F01FF
# Known SDDL trustee aliases used as a fallback when ConvertStringSidToSidW
# does not accept an alias directly. LA (builtin Administrator, RID 500) is
# resolved by the API for the current machine domain.
_SID_ALIASES={'SY':'S-1-5-18','LS':'S-1-5-19','NS':'S-1-5-20','BA':'S-1-5-32-544',
              'OW':'S-1-3-4','WD':'S-1-1-0'}
_RIGHT_BITS={'CC':0x1,'DC':0x2,'LC':0x4,'SW':0x8,'RP':0x10,'WP':0x20,'DT':0x40,'LO':0x80,
             'CR':0x100,'SD':0x10000,'DE':0x10000,'RC':0x20000,'WD':0x40000,'WO':0x80000,
             'FA':_FULL_FILE,'FR':0x120089,'FW':0x120116,'FX':0x1200A0,
             'GA':0x10000000,'GR':0x80000000,'GW':0x40000000,'GX':0x20000000}

def checked(ok):
    if not ok:
        raise c.WinError(c.get_last_error())

def _free(block):
    if block:
        kernel.LocalFree(c.cast(block,ptr) if not isinstance(block,ptr) else block)

def _sid_text(psid):
    text=w.LPWSTR()
    checked(adv.ConvertSidToStringSidW(c.cast(psid,ptr),ref(text)))
    try:
        return text.value
    finally:
        _free(text)

def _token_buffer(info_class):
    token=w.HANDLE()
    checked(adv.OpenProcessToken(ptr(-1),8,ref(token)))
    try:
        size=w.DWORD()
        ok=adv.GetTokenInformation(token,info_class,None,0,ref(size))
        err=c.get_last_error()
        if not ok and (err!=ERROR_INSUFFICIENT_BUFFER or not size.value):
            raise c.WinError(err)
        if not size.value:
            raise c.WinError(err or ERROR_INSUFFICIENT_BUFFER)
        data=c.create_string_buffer(size.value)
        checked(adv.GetTokenInformation(token,info_class,data,size,ref(size)))
        return data
    finally:
        kernel.CloseHandle(token)

@lru_cache(maxsize=1)
def user():
    data=_token_buffer(1)  # TokenUser
    return _sid_text(ptr.from_buffer(data).value)

@lru_cache(maxsize=1)
def token_owner():
    """Canonical SID string of the process token owner (BA when elevated)."""
    data=_token_buffer(4)  # TokenOwner
    return _sid_text(ptr.from_buffer(data).value)

@lru_cache(maxsize=1)
def _user_bytes():
    return _sid_bytes(user())

def _sid_bytes(text):
    """Binary SID for a literal SID or a standard SDDL alias; None if unknown."""
    if not isinstance(text,str) or not text:
        return None
    for candidate in (text,_SID_ALIASES.get(text)):
        if not candidate:
            continue
        psid=ptr()
        if not adv.ConvertStringSidToSidW(candidate,ref(psid)) or not psid:
            continue
        try:
            if not adv.IsValidSid(psid):
                continue
            length=adv.GetLengthSid(psid)
            if length:
                return c.string_at(psid,length)
        finally:
            _free(psid)
    return None

def _full_control(rights):
    token=(rights or '').strip()
    if not token:
        return False
    upper=token.upper()
    if upper in ('FA','GA'):
        return True
    if re.fullmatch(r'0[xX][0-9a-fA-F]+',token):
        try:
            value=int(token,16)
            return bool(value&0x10000000) or (value&_FULL_FILE==_FULL_FILE)
        except ValueError:
            return False
    if len(token)%2:
        return False
    value=0
    for i in range(0,len(token),2):
        bit=_RIGHT_BITS.get(token[i:i+2].upper())
        if bit is None:
            return False
        value|=bit
    return bool(value&0x10000000) or (value&_FULL_FILE==_FULL_FILE)

def _reparse(st):
    return _stat.S_ISLNK(st.st_mode) or bool(getattr(st,'st_file_attributes',0)&_REPARSE_ATTRIBUTE)

class Attributes(c.Structure):
    _fields_=[('length',w.DWORD),('descriptor',ptr),('inherit',w.BOOL)]

def mkdir(path):
    sd=ptr()
    acl='O:'+user()+'D:P(A;OICI;FA;;;'+user()+')'
    checked(adv.ConvertStringSecurityDescriptorToSecurityDescriptorW(acl,1,ref(sd),None))
    try:
        attrs=Attributes(c.sizeof(Attributes),sd,False)
        checked(kernel.CreateDirectoryW(str(path),c.cast(ref(attrs),c.c_void_p)))
    finally:
        _free(sd)

def descriptor(path):
    # Refuse to follow links or junctions when reading a security descriptor.
    if _reparse(os.lstat(str(path))):
        raise OSError(1921,'拒绝读取重解析点或符号链接的安全描述符')
    size=w.DWORD()
    ok=adv.GetFileSecurityW(str(path),5,None,0,ref(size))
    err=c.get_last_error()
    if not ok and (err!=ERROR_INSUFFICIENT_BUFFER or not size.value):
        raise c.WinError(err)
    if not size.value:
        raise c.WinError(err or ERROR_INSUFFICIENT_BUFFER)
    data=c.create_string_buffer(size.value)
    checked(adv.GetFileSecurityW(str(path),5,data,size,ref(size)))
    text=w.LPWSTR()
    checked(adv.ConvertSecurityDescriptorToStringSecurityDescriptorW(data,1,5,ref(text),None))
    try:
        return text.value
    finally:
        _free(text)

def private(path,directory=False):
    s=descriptor(path)
    owner,sep,acl=s.partition('D:')
    if not sep or not owner.startswith('O:'):
        return False
    me=_user_bytes()
    if not me:
        return False
    owner_ok=me==_sid_bytes(owner[2:])
    if not owner_ok and not directory:
        # UAC-elevated writers may create files owned by the token owner
        # (usually BA). Accept only when TokenOwner really is that SID and
        # the DACL still grants the current user explicit full control.
        elevated=token_owner()=='S-1-5-32-544'
        owner_ok=elevated and _sid_bytes(owner[2:])==_sid_bytes('BA')
    if not owner_ok:
        return False
    match=re.fullmatch(r'([A-Z]*)(\([^()]+\)(?:\([^()]+\))*)',acl)
    if not match or (directory and 'P' not in match[1]):
        return False
    allowed=False
    principals={_sid_bytes('SY'),_sid_bytes('BA'),_sid_bytes('OW')}
    for row in re.findall(r'\(([^()]+)\)',match[2]):
        fields=row.split(';')
        if len(fields)!=6 or fields[0]!='A' or fields[3] or fields[4]:
            return False
        trustee=_sid_bytes(fields[5])
        if not trustee:
            return False
        is_me=trustee==me
        if not is_me and trustee not in principals:
            return False
        flags=fields[1]
        if is_me:
            if 'NP' in flags or not _full_control(fields[2]):
                return False
            # OW is a restricting owner-rights SID: only an explicit ACE for the
            # current user SID (or its alias resolving to the same binary SID) grants.
            if 'IO' not in flags:
                allowed |= (not directory) or ('OI' in flags and 'CI' in flags)
    return allowed
