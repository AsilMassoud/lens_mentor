"""{% asset 'app/style.css' %}: like {% static %}, plus the file's last-modified time as ?v=...

Browsers keep CSS and JavaScript files in their cache and may reuse an old copy after the file has
changed (Django's development server sends no instruction about when to check again). Adding the
modification time to the address means a changed file has a new address, so the browser fetches it.
This is called cache busting.
"""
import os

from django import template
from django.contrib.staticfiles import finders
from django.templatetags.static import static

register = template.Library()


@register.simple_tag
def asset(path):
    url = static(path)
    found = finders.find(path)
    if found:
        url += f"?v={int(os.path.getmtime(found))}"
    return url
