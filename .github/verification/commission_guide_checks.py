"""Read-only verification of the standalone Commissions handbook release."""
import hashlib
import json
from pathlib import Path
from odoo.modules.module import get_module_resource

module = env['ir.module.module'].sudo().search([('name', '=', 'commission')], limit=1)
assert module.state == 'installed', module.state
assert module.latest_version == '17.0.1.4.0', module.latest_version
menu = env.ref('commission.commission_handbook_menu').sudo()
assert menu.active and menu.parent_id == env.ref('commission.menu_commission')
assert menu.action.url == '/commission/static/handbook/index.html'
assert menu.action.target == 'new'
assert env.ref('commission.group_commission_user') in menu.groups_id
root = Path(get_module_resource('commission', 'static', 'handbook'))
page = (root / 'index.html').read_text(encoding='utf-8')
assert 'خطوة بخطوة بالمصري' in page and '28.80' in page
chapters = json.loads((root / 'chapters.json').read_text(encoding='utf-8'))
assert len(chapters) == 13
assert all(a['start'] < b['start'] for a, b in zip(chapters, chapters[1:]))
assert (root / 'commissions-course.mp4').stat().st_size > 10_000_000
assert len(list((root / 'images').glob('*.jpg'))) >= 9
print('COMMISSIONS_HANDBOOK_VERIFIED=' + json.dumps({
    'version': module.latest_version, 'menu_id': menu.id,
    'chapters': len(chapters), 'video_bytes': (root / 'commissions-course.mp4').stat().st_size,
    'video_sha256': hashlib.sha256((root / 'commissions-course.mp4').read_bytes()).hexdigest(),
}), flush=True)
