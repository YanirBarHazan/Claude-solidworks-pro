"""SolidWorks objects for `swx run` scripts that cannot fall into the early / late binding traps.

The tab's logs (2026-11-25 .. 12-09): 28% of the scripts failed, almost all on the same few binding mistakes -
    'str' object is not callable        f.Name()  (a property called like a method)
    'bool' object is not callable       comp.IsSuppressed  read as a property on a late-bound object, then called
    'function' object has no attribute  sw.GetMathUtility.CreatePoint(...)  (a method used without ())
    IModelDoc2 has no attribute GetComponents   an assembly method on the generic document interface
    Type mismatch / Member not found    a late-bound call on an object that was never typed with T()
The fix used to be "always wrap with T(obj, 'IFace')"; scripts forgot it. `Auto` does it for them:

    a = Auto(obj)            the interface is known from the call that returned it (RETURNS), from the object's
                             early-bound class, or asked once from the object itself (its type information)
    a.Name / a.Name()        both work: a property read gives a value that may also be called
    a.GetTitle / a.GetTitle()   both work: a method named without () is called when its result is used
    doc.GetComponents(True)  an IModelDoc2 that is an assembly also answers IAssemblyDoc (part / drawing alike)
    every object a call returns is an Auto again; an Auto passed into a COM call is the COM object itself
    T(a, 'IFace')            still works (it reads `_oleobj_`)

Off for one script with a line `# swauto: off`, or for all with SWX_AUTO=0: then the raw objects, as before.
Pure Python with an injectable interface module: tests/test_swauto.py runs it on fake interfaces."""
import difflib

# what a call returns, when its name alone tells (saves asking the object - one more round trip to SolidWorks)
RETURNS = {
    "FirstFeature": "IFeature", "GetNextFeature": "IFeature", "FeatureByName": "IFeature",
    "GetFirstSubFeature": "IFeature", "GetNextSubFeature": "IFeature", "FeatureByPositionReverse": "IFeature",
    "GetComponents": "IComponent2", "GetChildren": "IComponent2", "GetRootComponent3": "IComponent2",
    "GetComponentByName": "IComponent2", "GetParent": "IComponent2",
    "ActiveDoc": "IModelDoc2", "GetModelDoc2": "IModelDoc2", "GetOpenDocumentByName": "IModelDoc2",
    "OpenDoc6": "IModelDoc2", "NewDocument": "IModelDoc2", "GetFirstDocument": "IModelDoc2",
    "ActivateDoc3": "IModelDoc2",
    "Extension": "IModelDocExtension", "SelectionManager": "ISelectionMgr", "FeatureManager": "IFeatureManager",
    "SketchManager": "ISketchManager", "ConfigurationManager": "IConfigurationManager",
    "ActiveConfiguration": "IConfiguration", "GetMathUtility": "IMathUtility", "GetEquationMgr": "IEquationMgr",
    "GetBodies2": "IBody2", "GetFaces": "IFace2", "GetEdges": "IEdge", "GetSurface": "ISurface",
    "GetCurve": "ICurve", "GetActiveSketch2": "ISketch", "GetSketch": "ISketch", "GetSketchSegments": "ISketchSegment",
    "GetSketchPoints2": "ISketchPoint", "CustomPropertyManager": "ICustomPropertyManager",
    "GetCustomPropertyManager": "ICustomPropertyManager", "Transform2": "IMathTransform",
    "CreatePoint": "IMathPoint", "CreateVector": "IMathVector", "CreateTransform": "IMathTransform",
    "MultiplyTransform": None, "GetFirstView": "IView", "GetNextView": "IView", "IGetCurrentSheet": "ISheet",
    "GetCurrentSheet": "ISheet", "GetDisplayDimension": "IDisplayDimension", "GetDimension": "IDimension",
    "Parameter": "IDimension", "GetMates": "IMate2", "MateEntity": "IMateEntity2",
}
DOC_TYPES = {1: "IPartDoc", 2: "IAssemblyDoc", 3: "IDrawingDoc"}


class _CallableStr(str):
    __slots__ = ()

    def __call__(self, *a, **k):
        return self


class _CallableInt(int):
    __slots__ = ()

    def __call__(self, *a, **k):
        return self


class _CallableFloat(float):
    __slots__ = ()

    def __call__(self, *a, **k):
        return self


class _CallableTuple(tuple):
    __slots__ = ()

    def __call__(self, *a, **k):
        return self


class _CallableBool(int):
    """A bool that may also be called. bool cannot be subclassed: an int 0 / 1 that prints True / False."""
    __slots__ = ()

    def __call__(self, *a, **k):
        return bool(self)

    def __repr__(self):
        return repr(bool(self))

    __str__ = __repr__


def _is_com(v):
    return hasattr(v, "_oleobj_") or type(v).__name__ in ("PyIDispatch", "PyIUnknown")


class Auto:
    """One SolidWorks COM object, typed on demand. See the module docstring."""
    __slots__ = ("_ole", "_mod", "_names", "_typed", "_dyn", "_doc_done")

    def __init__(self, obj, iface=None, mod=None):
        ole = getattr(obj, "_oleobj_", obj)
        if type(ole).__name__ == "PyIUnknown":
            import pythoncom
            ole = ole.QueryInterface(pythoncom.IID_IDispatch)
        object.__setattr__(self, "_ole", ole)
        object.__setattr__(self, "_mod", mod if mod is not None else _default_mod())
        names = []
        cls = type(obj).__name__
        for n in (iface, cls if hasattr(self._mod, cls) else None):
            if n and hasattr(self._mod, n) and n not in names:
                names.append(n)
        object.__setattr__(self, "_names", names)
        object.__setattr__(self, "_typed", {})
        object.__setattr__(self, "_dyn", None)
        object.__setattr__(self, "_doc_done", False)
        if not names:                      # not known from the call: ask the object (one round trip, once)
            n = _typeinfo_name(self._ole)
            for cand in (n, "I" + n if n else None):
                if cand and hasattr(self._mod, cand):
                    names.append(cand)
                    break

    # ---- the object as COM sees it
    @property
    def _oleobj_(self):
        return self._ole

    def __repr__(self):
        return f"<Auto {'/'.join(self._names) or 'IDispatch'}>"

    def __bool__(self):
        return True

    def __eq__(self, other):
        o = getattr(other, "_oleobj_", other)
        try:
            return self._ole == o
        except Exception:
            return self is other

    def __hash__(self):
        return id(self._ole)

    # ---- typing
    def _wrapper(self, name):
        w = self._typed.get(name)
        if w is None:
            w = getattr(self._mod, name)(self._ole)
            self._typed[name] = w
        return w

    def _more_names(self):
        """A document answers for its own kind too (IModelDoc2 -> IAssemblyDoc / IPartDoc / IDrawingDoc).
        Asked only when a name was not found: one GetType() call, once."""
        if self._doc_done or "IModelDoc2" not in self._names:
            return False
        object.__setattr__(self, "_doc_done", True)
        try:
            k = DOC_TYPES.get(self._wrapper("IModelDoc2").GetType())
        except Exception:
            return False
        if k and hasattr(self._mod, k) and k not in self._names:
            self._names.append(k)
            return True
        return False

    def _other_doc_kind(self, name):
        """-> the document interface (IAssemblyDoc / IPartDoc / IDrawingDoc) that has `name` when this document
        is another kind, else None. The logs: 'GetComponents on a part' cost a failed run and a retry each time."""
        if "IModelDoc2" not in self._names:
            return None
        for k in DOC_TYPES.values():
            if k in self._names or not hasattr(self._mod, k):
                continue
            cls = getattr(self._mod, k)
            if name in getattr(cls, "_prop_map_get_", {}) or callable(getattr(cls, name, None)):
                return k
        return None

    def _find(self, name):
        """-> ("prop" | "method", wrapper) for the first interface that has `name`, else None."""
        while True:
            for n in self._names:
                w = self._wrapper(n)
                cls = type(w)
                if name in getattr(cls, "_prop_map_get_", {}):
                    return "prop", w
                if callable(getattr(cls, name, None)):
                    return "method", w
            if not self._more_names():
                return None

    def _dynamic(self):
        if self._dyn is None:
            import win32com.client
            object.__setattr__(self, "_dyn", win32com.client.dynamic.Dispatch(self._ole))
        return self._dyn

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        hit = self._find(name)
        if hit is not None:
            kind, w = hit
            if kind == "prop":
                return wrap(getattr(w, name), self._mod, RETURNS.get(name))
            return _Method(getattr(w, name), name, self._mod)
        if self._names:                 # typed and still unknown: a typo or the wrong object - say which
            known = set()
            for n in self._names:
                cls = type(self._wrapper(n))
                known |= set(getattr(cls, "_prop_map_get_", {})) | {k for k in dir(cls) if not k.startswith("_")}
            other = self._other_doc_kind(name)
            if other:                   # GetComponents on a part: say what the document is, not just "no such name"
                try:
                    mine = DOC_TYPES.get(self._wrapper("IModelDoc2").GetType(), "another kind")
                except Exception:
                    mine = "another kind"
                raise AttributeError(f"{name!r} belongs to {other}, but this document is {mine}: "
                                     f"work on the right document (assembly / part / drawing), e.g. --doc PATH")
            close = difflib.get_close_matches(name, known, n=3)
            raise AttributeError(f"{'/'.join(self._names)} has no {name!r}" +
                                 (f" (did you mean {', '.join(close)}?)" if close else ""))
        v = getattr(self._dynamic(), name)          # not typed: late binding, with the same safety nets
        return _Method(v, name, self._mod) if callable(v) and not _is_com(v) else wrap(v, self._mod, RETURNS.get(name))

    def __setattr__(self, name, value):
        value = unwrap(value)
        for n in self._names:
            w = self._wrapper(n)
            if name in getattr(type(w), "_prop_map_put_", {}):
                setattr(w, name, value)
                return
        if self._more_names():
            return self.__setattr__(name, value)
        setattr(self._dynamic() if not self._names else self._wrapper(self._names[0]), name, value)


class _Method:
    """A COM method. Called: arguments unwrapped, result wrapped. Used without () (`sw.GetMathUtility.CreatePoint`,
    `if doc.GetSaveFlag:`): it is called first, with no arguments, and the result is used."""
    __slots__ = ("_f", "_name", "_mod")

    def __init__(self, f, name, mod):
        self._f, self._name, self._mod = f, name, mod

    def __call__(self, *a, **k):
        try:
            r = self._f(*[unwrap(x) for x in a], **{x: unwrap(y) for x, y in k.items()})
        except Exception as e:      # wrong argument count / type: the next try needs the signature, not a search
            note = signature_note(self._f, self._name, len(a) + len(k), e)
            if note and hasattr(e, "add_note"):
                e.add_note(note)
            raise
        return wrap(r, self._mod, RETURNS.get(self._name))

    def _value(self):
        return self()

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        return getattr(self._value(), name)

    def __bool__(self):
        return bool(self._value())

    def __iter__(self):
        return iter(self._value())

    def __len__(self):
        return len(self._value())

    def __getitem__(self, i):
        return self._value()[i]

    def __eq__(self, other):
        return self._value() == other

    def __hash__(self):
        return id(self)

    def __str__(self):
        return str(self._value())

    def __float__(self):
        return float(self._value())

    def __int__(self):
        return int(self._value())

    def __repr__(self):
        return f"<method {self._name}>"


ARG_ERRORS = ("Invalid number of parameters", "Type mismatch", "positional argument", "required positional",
              "takes from", "takes exactly", "were given", "Parameter not optional", "DISP_E_BADPARAMCOUNT",
              "DISP_E_TYPEMISMATCH", "-2147352562", "-2147352571")


def signature_note(f, name, given, exc):
    """'Called Foo with 3 arguments; it takes (A, B, C=..)' for an argument-count / type error, else None.
    The early-bound wrapper (makepy) knows the parameter names; a late-bound call does not (None then)."""
    if not any(m in f"{exc} {getattr(exc, 'args', '')}" for m in ARG_ERRORS):
        return None
    import inspect
    try:
        params = [p for p in inspect.signature(f).parameters.values() if p.name != "self"]
    except (TypeError, ValueError):
        return None
    if not params:
        return None
    need = sum(1 for p in params if p.default is inspect.Parameter.empty)
    shown = ", ".join(p.name if p.default is inspect.Parameter.empty else f"{p.name}=" for p in params)
    return (f"{name} was called with {given} argument(s); it takes {need}"
            f"{'' if need == len(params) else f'..{len(params)}'}: {name}({shown}) - check order and types")


def wrap(v, mod=None, iface=None):
    """A value from SolidWorks as a script should get it."""
    if v is None or isinstance(v, (Auto, _Method)):
        return v
    if isinstance(v, bool):
        return _CallableBool(v)
    if isinstance(v, str):
        return _CallableStr(v)
    if isinstance(v, int):
        return _CallableInt(v)
    if isinstance(v, float):
        return _CallableFloat(v)
    if isinstance(v, (tuple, list)):
        if any(_is_com(x) for x in v):
            return _CallableTuple(wrap(x, mod, iface) if _is_com(x) else x for x in v)
        return _CallableTuple(v) if isinstance(v, tuple) else v
    if _is_com(v):
        return Auto(v, iface, mod)
    return v


def unwrap(v):
    """What a COM call needs: an Auto -> its COM object; plain values as they are."""
    if isinstance(v, Auto):
        return v._ole
    if isinstance(v, _Method):
        return v()
    if isinstance(v, _CallableBool):
        return bool(v)
    if isinstance(v, (_CallableStr, _CallableInt, _CallableFloat)):
        return type(v).__mro__[1](v)
    if isinstance(v, (tuple, list)):
        return tuple(unwrap(x) for x in v) if isinstance(v, tuple) else [unwrap(x) for x in v]
    return v


def _typeinfo_name(ole):
    try:
        return ole.GetTypeInfo().GetDocumentation(-1)[0]
    except Exception:
        return None


def _default_mod():
    import sw_common
    return sw_common.swmod


def enabled(source=""):
    import os
    return os.environ.get("SWX_AUTO", "1") != "0" and "# swauto: off" not in (source or "")
