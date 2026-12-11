"""swauto.Auto on fake early-bound interfaces: the binding mistakes the tab's logs showed no longer fail."""
import os
import sys
import types

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "skill", "solidworks-api", "scripts"))
import swauto  # noqa: E402


class PyIDispatch:
    """A fake COM object (named like pywin32's): what it is, its property values and what its methods return."""
    def __init__(self, kind, **data):
        self.kind, self.data = kind, data

    def GetTypeInfo(self):
        kind = self.kind
        return types.SimpleNamespace(GetDocumentation=lambda i: (kind, None, None, None))


Ole = PyIDispatch


class Base:
    _prop_map_get_ = {}
    _prop_map_put_ = {}

    def __init__(self, ole):
        self._oleobj_ = ole

    def __getattr__(self, name):
        if name in type(self)._prop_map_get_:
            return self._oleobj_.data[name]
        raise AttributeError(name)

    def __setattr__(self, name, value):
        if name in type(self)._prop_map_put_:
            self._oleobj_.data[name] = value
        else:
            object.__setattr__(self, name, value)


def method(name):
    def f(self, *a):
        v = self._oleobj_.data[name]
        return v(*a) if callable(v) else v
    return f


mod = types.SimpleNamespace()


class IModelDoc2(Base):
    _prop_map_get_ = {"Extension": 1}
    GetTitle = method("GetTitle")
    GetType = method("GetType")


class IAssemblyDoc(Base):
    GetComponents = method("GetComponents")


class IComponent2(Base):
    _prop_map_get_ = {"Name2": 1}
    _prop_map_put_ = {"Name2": 1}
    IsSuppressed = method("IsSuppressed")


class IFeature(Base):
    _prop_map_get_ = {"Name": 1}
    GetTypeName2 = method("GetTypeName2")
    GetNextFeature = method("GetNextFeature")


class IModelDocExtension(Base):
    pass


class IMathUtility(Base):
    CreatePoint = method("CreatePoint")


class ISldWorks(Base):
    GetMathUtility = method("GetMathUtility")
    _prop_map_get_ = {"ActiveDoc": 1}


for c in (IModelDoc2, IAssemblyDoc, IComponent2, IFeature, IModelDocExtension, IMathUtility, ISldWorks):
    setattr(mod, c.__name__, c)


def asm_doc():
    comps = (Ole("IComponent2", Name2="A-1", IsSuppressed=False), Ole("IComponent2", Name2="B-1", IsSuppressed=True))
    return Ole("IModelDoc2", GetTitle="top.SLDASM", GetType=2, GetComponents=lambda top: comps,
               Extension=Ole("IModelDocExtension"))


def test_document_answers_for_its_kind():
    doc = swauto.Auto(asm_doc(), "IModelDoc2", mod)
    comps = doc.GetComponents(True)             # IModelDoc2 has no GetComponents: IAssemblyDoc answers
    assert [c.Name2 for c in comps] == ["A-1", "B-1"]
    assert isinstance(comps[0], swauto.Auto) and "IComponent2" in repr(comps[0])


def test_property_and_method_both_ways():
    doc = swauto.Auto(asm_doc(), "IModelDoc2", mod)
    assert doc.GetTitle() == "top.SLDASM" and doc.GetTitle == "top.SLDASM"
    c = doc.GetComponents(True)[1]
    assert c.Name2() == "B-1" and c.Name2 == "B-1"          # a property called like a method
    assert c.IsSuppressed() and c.IsSuppressed               # a method read like a property
    assert repr(c.IsSuppressed()) == "True"


def test_method_without_parentheses_chains():
    sw = swauto.Auto(Ole("ISldWorks", GetMathUtility=Ole("IMathUtility", CreatePoint=lambda a: Ole("IMathPoint"))),
                     "ISldWorks", mod)
    p = sw.GetMathUtility.CreatePoint([0, 0, 0])            # forgot () after GetMathUtility
    assert isinstance(p, swauto.Auto)


def test_type_from_call_name_and_typeinfo():
    f2 = Ole("IFeature", Name="Boss2", GetTypeName2="Extrusion", GetNextFeature=None)
    f1 = Ole("IFeature", Name="Boss1", GetTypeName2="Extrusion", GetNextFeature=f2)
    f = swauto.Auto(f1, None, mod)                           # type from the object's type information
    names = []
    while f is not None:
        names.append(f.Name)
        f = f.GetNextFeature()
    assert names == ["Boss1", "Boss2"]


def test_auto_goes_into_com_calls_as_the_com_object():
    seen = []
    ole = Ole("IAssemblyDoc", GetComponents=lambda x: seen.append(x) or ())
    doc = swauto.Auto(ole, "IAssemblyDoc", mod)
    other = swauto.Auto(Ole("IFeature"), "IFeature", mod)
    doc.GetComponents(other)
    assert seen[0] is other._oleobj_
    assert swauto.unwrap(swauto.wrap(True)) is True and type(swauto.unwrap(swauto.wrap("x"))) is str


def test_set_property():
    c = swauto.Auto(Ole("IComponent2", Name2="A-1"), "IComponent2", mod)
    c.Name2 = "C-1"
    assert c.Name2 == "C-1"


def test_typo_names_the_close_match():
    doc = swauto.Auto(asm_doc(), "IModelDoc2", mod)
    try:
        doc.GetComponets(True)
    except AttributeError as e:
        assert "GetComponents" in str(e)
    else:
        raise AssertionError("no error")


def test_switch_off():
    assert swauto.enabled("x = 1")
    assert not swauto.enabled("# swauto: off\nx = 1")


class IPartDoc(Base):
    FeatureByName = method("FeatureByName")


mod.IPartDoc = IPartDoc


def test_assembly_call_on_a_part_says_the_document_kind():
    part = Ole("IModelDoc2", GetTitle="p.SLDPRT", GetType=1)
    doc = swauto.Auto(part, "IModelDoc2", mod)
    try:
        doc.GetComponents(True)
    except AttributeError as e:
        assert "IAssemblyDoc" in str(e) and "IPartDoc" in str(e)
    else:
        raise AssertionError("no error")


def test_wrong_argument_count_names_the_signature():
    class IFake(Base):
        def AddMate(self, Kind, Align, Flip, Dist=0):
            raise TypeError("Invalid number of parameters.")
    mod.IFake = IFake
    a = swauto.Auto(Ole("IFake"), "IFake", mod)
    try:
        a.AddMate(1, 2)
    except TypeError as e:
        note = " ".join(getattr(e, "__notes__", []))
        assert "AddMate(Kind, Align, Flip, Dist=)" in note and "with 2 argument" in note
        import scriptcheck
        assert "AddMate(" in scriptcheck.explain(e).get("signature", "")
    else:
        raise AssertionError("no error")
