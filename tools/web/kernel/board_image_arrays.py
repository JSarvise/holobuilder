"""Relocate pointer-free ctypes arrays into a pool's immutable board image."""

import ctypes
import hashlib
import pickle
import struct

from hbuilder.domain import board_image


class _Buffer(ctypes.Structure):
    _fields_ = [
        ("buf", ctypes.c_void_p),
        ("owner", ctypes.c_void_p),
        ("length", ctypes.c_ssize_t),
        ("itemsize", ctypes.c_ssize_t),
        ("readonly", ctypes.c_int),
        ("ndim", ctypes.c_int),
        ("format", ctypes.c_char_p),
        ("shape", ctypes.c_void_p),
        ("strides", ctypes.c_void_p),
        ("suboffsets", ctypes.c_void_p),
        ("internal", ctypes.c_void_p),
    ]


_get_buffer = ctypes.PYFUNCTYPE(ctypes.c_int, ctypes.py_object, ctypes.POINTER(_Buffer), ctypes.c_int)(
    ("PyObject_GetBuffer", ctypes.pythonapi)
)
_release_buffer = ctypes.PYFUNCTYPE(None, ctypes.POINTER(_Buffer))(("PyBuffer_Release", ctypes.pythonapi))


def pack(plan_type, counts, arrays, groups):
    image = board_image.active
    if image is None:
        return plan_type(*counts, *arrays), arrays
    data = bytearray(32)
    offsets = []
    for array in arrays:
        offsets.append(len(data))
        data.extend(bytes(array))
        data.extend(bytes(-len(data) % 8))
    struct.pack_into("<8I", data, 0, *offsets, *(ctypes.sizeof(a) for a in arrays))
    identity = hashlib.sha256(pickle.dumps((counts, groups), protocol=5)).digest()
    view = image.record("binding", bytes(data), identity)
    buffer = _Buffer()
    _get_buffer(view, ctypes.byref(buffer), 0)
    try:
        pointers = [
            ctypes.cast(buffer.buf + off, ctypes.POINTER(a._type_)) for off, a in zip(offsets, arrays)
        ]
        if image.check and any(
            ctypes.string_at(p, ctypes.sizeof(a)) != bytes(a) for p, a in zip(pointers, arrays)
        ):
            raise AssertionError("relocated kernel arrays differ")
        return plan_type(*counts, *pointers), view
    finally:
        _release_buffer(ctypes.byref(buffer))
