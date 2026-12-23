from sqlalchemy import or_

from app.models import User


def match_account(query: str):
    term = query.strip()
    digits = term.removeprefix("#")
    if digits.isascii() and digits.isdecimal() and len(digits) <= 10 and int(digits) <= 2147483647:
        exact = User.id == int(digits)
        if term.startswith("#"):
            return exact
    else:
        exact = None
    names = or_(User.username.icontains(term, autoescape=True), User.display_name.icontains(term, autoescape=True))
    return names if exact is None else names | exact
