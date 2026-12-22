# Que apps estan usando un microfono ahora. Sale del grabador de reuniones propio.
import ctypes
import pathlib
from ctypes import POINTER, byref, c_int, c_uint, c_void_p, wintypes


def programa(pid):
    """Nombre del .exe, sin la extension. Vacio si Windows no lo deja ver."""
    k = ctypes.windll.kernel32
    k.OpenProcess.restype = c_void_p
    h = k.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return ""
    try:
        ruta, largo = ctypes.create_unicode_buffer(1024), wintypes.DWORD(1024)
        return pathlib.Path(ruta.value).stem if k.QueryFullProcessImageNameW(c_void_p(h), 0, ruta, byref(largo)) else ""
    finally:
        k.CloseHandle(c_void_p(h))


def usan_el_microfono():
    """[(pid, nombre del programa)] de cada app que esta capturando de algun microfono ahora, segun el audio de
    Windows (WASAPI). El registro de permisos de Windows no sirve para esto: a veces no anota a nadie.
    COM a mano con ctypes, para no sumar dependencias. None si no se pudo saber."""
    class GUID(ctypes.Structure):
        _fields_ = [("d1", ctypes.c_ulong), ("d2", ctypes.c_ushort), ("d3", ctypes.c_ushort), ("d4", ctypes.c_ubyte * 8)]

    ole = ctypes.windll.ole32

    def guid(texto):
        g = GUID()
        ole.IIDFromString(ctypes.c_wchar_p("{" + texto + "}"), byref(g))
        return g

    def com(obj, i, tipos=(), *args):  # metodo i de la vtable de la interfaz obj
        vtabla = ctypes.cast(obj, POINTER(POINTER(c_void_p)))[0]
        return ctypes.WINFUNCTYPE(ctypes.HRESULT, c_void_p, *tipos)(vtabla[i])(obj, *args)

    usando, abiertos = [], []  # abiertos: lo que hay que soltar (Release) pase lo que pase
    hr = ole.CoInitializeEx(None, 0)  # en el hilo principal ya lo inicio soundcard: entonces da 1 o RPC_E_CHANGED_MODE
    try:
        enum = c_void_p()
        ole.CoCreateInstance.restype = ctypes.HRESULT
        ole.CoCreateInstance(byref(guid("BCDE0395-E52F-467C-8E3D-C4579291692E")), None, 23,  # MMDeviceEnumerator
                             byref(guid("A95664D2-9614-4F35-A746-DE8DB63617E6")), byref(enum))
        abiertos.append(enum)
        col = c_void_p()
        com(enum, 3, (c_uint, c_uint, POINTER(c_void_p)), 1, 1, byref(col))  # EnumAudioEndpoints(eCapture, ACTIVE)
        abiertos.append(col)
        n = c_uint()
        com(col, 3, (POINTER(c_uint),), byref(n))
        iid_mgr2, iid_ctl2 = guid("77AA99A0-1BD6-484F-8BC7-2C654C9A9B6F"), guid("BFB7FF88-7239-4FC9-8FA2-07C950BE9C6D")
        for i in range(n.value):
            dev, mgr, sen = c_void_p(), c_void_p(), c_void_p()
            com(col, 4, (c_uint, POINTER(c_void_p)), i, byref(dev))
            abiertos.append(dev)
            com(dev, 3, (POINTER(GUID), wintypes.DWORD, c_void_p, POINTER(c_void_p)), byref(iid_mgr2), 23, None, byref(mgr))
            abiertos.append(mgr)
            com(mgr, 5, (POINTER(c_void_p),), byref(sen))  # IAudioSessionManager2::GetSessionEnumerator
            abiertos.append(sen)
            m = c_int()
            com(sen, 3, (POINTER(c_int),), byref(m))
            for j in range(m.value):
                ctl, ctl2, est, pid = c_void_p(), c_void_p(), c_int(), wintypes.DWORD()
                com(sen, 4, (c_int, POINTER(c_void_p)), j, byref(ctl))
                abiertos.append(ctl)
                com(ctl, 3, (POINTER(c_int),), byref(est))
                if est.value != 1:  # AudioSessionStateActive: la que quedo de antes figura Inactive
                    continue
                com(ctl, 0, (POINTER(GUID), POINTER(c_void_p)), byref(iid_ctl2), byref(ctl2))
                abiertos.append(ctl2)
                com(ctl2, 14, (POINTER(wintypes.DWORD),), byref(pid))  # IAudioSessionControl2::GetProcessId
                if pid.value:
                    usando.append((pid.value, programa(pid.value)))
    except Exception:  # noqa: BLE001  (corre todo el tiempo: una falla aca no la puede frenar)
        usando = None
    finally:
        for obj in reversed(abiertos):
            if obj.value:
                try:
                    com(obj, 2)  # Release
                except Exception:  # noqa: BLE001
                    pass
        if hr in (0, 1):
            ole.CoUninitialize()
    return usando
