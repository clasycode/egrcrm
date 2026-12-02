import re
import phonenumbers

def normalized_contact(kind, raw):
    if kind in ('phone', 'fax'):
        return messenger_phone(raw)
    if kind == 'email':
        from django.core.exceptions import ValidationError
        from django.core.validators import validate_email

        value = raw.strip()
        try:
            validate_email(value)
        except ValidationError:
            return ''
        local, domain = value.rsplit('@', 1)
        return f'{local}@{domain.casefold()}'
    if kind == 'site':
        from .websites import safe_url

        value = raw.strip()
        if '://' not in value:
            value = 'https://' + value
        try:
            return safe_url(value)
        except ValueError:
            return ''
    return raw.strip().casefold()


def contact_parts(kind, raw):
    if kind not in ('phone', 'email', 'fax'):
        return [raw]
    parts = [part.strip() for part in re.split(r'[;,\n]+', raw) if part.strip()]
    return parts or [raw]


def search_contact(raw):
    if re.fullmatch(r'[+()0-9\s.\-/]+',raw) and any(c.isdigit() for c in raw):
        return re.sub(r'\D','',raw)
    return raw.casefold()


def messenger_phone(raw):
    """Only expose a single, valid E.164 number to messenger deep links."""
    if not re.fullmatch(r'[+0-9()\s.\-]+',raw.strip()): return ''
    try:
        phone=phonenumbers.parse(raw,'BY')
        if phonenumbers.is_valid_number(phone) and not phone.extension:
            return phonenumbers.format_number(phone,phonenumbers.PhoneNumberFormat.E164)
    except phonenumbers.NumberParseException: pass
    return ''
