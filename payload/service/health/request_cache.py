"""Read reuse within one synchronous request; never retain owner data across taps."""
from contextvars import ContextVar
from copy import deepcopy
from functools import wraps
from inspect import signature
from types import ModuleType

_reads = ContextVar('health_request_reads', default=None)


def clear():
    cache = _reads.get()
    if cache is not None:
        cache.clear()


def scoped(fn):
    @wraps(fn)
    def call(*args, **kwargs):
        if _reads.get() is not None:
            return fn(*args, **kwargs)
        token = _reads.set({})
        try:
            return fn(*args, **kwargs)
        finally:
            _reads.reset(token)
    return call


def _key(value):
    if isinstance(value, ModuleType):
        return ('module', value.__file__)
    if isinstance(value, dict):
        return tuple(sorted((k, _key(v)) for k, v in value.items()))
    if isinstance(value, (tuple, list)):
        return tuple(_key(v) for v in value)
    return value


def memoized(fn):
    sig = signature(fn)

    @wraps(fn)
    def call(*args, **kwargs):
        cache = _reads.get()
        if cache is None:
            return fn(*args, **kwargs)
        bound = sig.bind(*args, **kwargs)
        bound.apply_defaults()
        key = (fn.__code__.co_filename, fn.__qualname__, _key(bound.arguments))
        if key not in cache:
            result = fn(*args, **kwargs)
            # The first caller keeps the computed object; the cache holds its
            # own copy, so one deepcopy (not two) is paid per distinct read.
            cache[key] = deepcopy(result)
            return result
        return deepcopy(cache[key])
    return call
