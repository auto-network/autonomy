from tools.dashboard.plugins.design_studio.entrypoints.api import routes as _catalog
from tools.dashboard.plugins.design_studio.entrypoints.home import ROUTES as _home

routes = [*_home, *_catalog]
