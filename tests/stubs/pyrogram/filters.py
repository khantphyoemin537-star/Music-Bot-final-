"""Filters that remember their definition so static/registration tests can introspect them."""


class Filter:
    def __init__(self, kind, value=None, parts=None):
        self.kind, self.value, self.parts = kind, value, parts or []

    def __and__(self, other):
        return Filter("and", parts=[self, other])

    def __or__(self, other):
        return Filter("or", parts=[self, other])

    def leaves(self):
        if self.kind in ("and", "or"):
            for p in self.parts:
                yield from p.leaves()
        else:
            yield self


def command(commands, prefixes="/", case_sensitive=False):
    names = [commands] if isinstance(commands, str) else list(commands)
    return Filter("command", names)


def regex(pattern, flags=0):
    return Filter("regex", pattern)


def user(users=None):
    return Filter("user", users)


def create(func, name=None, **kw):
    return Filter("custom", func.__name__)


private = Filter("private")
group = Filter("group")
