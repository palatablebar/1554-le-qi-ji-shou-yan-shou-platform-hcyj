from .service import AliasObject, Flex

ReleaseAudit = Flex
SpotCheck = Flex
ShopAudit = Flex
Publication = Flex
ReleaseReport = Flex


def __getattr__(name):
    if name[:1].isupper():
        return AliasObject
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = ("Flex", "AliasObject", "ReleaseAudit", "SpotCheck", "ShopAudit",
           "Publication", "ReleaseReport")
