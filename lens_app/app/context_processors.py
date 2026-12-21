from .models import SiteNotice


def site_notice(request):
    """The newest active announcement, shown at the top of every page (see base.html)."""
    return {"site_notice": SiteNotice.objects.current().first()}
