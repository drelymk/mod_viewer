"""Keyboard access and responsive layout in the viewer workspace."""

from .payloads import model_payload
from .support import open_model, wait_loaded


def test_mesh_selection_and_visibility_have_independent_keyboard_controls(viewer):
    page = viewer({'fixture-01': model_payload(3)})
    open_model(page, 'fixture-01')
    wait_loaded(page, 3)
    names = page.locator('.mesh-name')
    eyes = page.locator('.draw-item .mesh-state-btn')
    names.first.focus()
    page.keyboard.press('Enter')
    assert names.first.get_attribute('aria-pressed') == 'true'
    names.nth(2).focus()
    page.keyboard.press('Shift+Enter')
    assert page.locator('.draw-item.selected').count() == 3
    names.nth(1).focus()
    page.keyboard.press('Control+Enter')
    assert names.nth(1).get_attribute('aria-pressed') == 'false'
    assert eyes.nth(1).get_attribute('aria-label')
    eyes.nth(1).focus()
    page.keyboard.press('Space')
    assert eyes.nth(1).get_attribute('aria-pressed') == 'false'
    assert page.locator('.draw-item.selected').count() == 2


def test_confirmation_contains_focus_and_restores_it(viewer):
    page = viewer({})
    page.locator('#settings-btn').focus()
    page.evaluate("""async () => {
      const {confirmDialog} = await import('./js/ui/dialogs.js');
      window.__confirmation = confirmDialog('Fixture confirmation');
    }""")
    assert page.evaluate('document.activeElement.id') == 'dialog-ok'
    for key in ('Tab', 'Shift+Tab', 'Shift+Tab', 'Tab'):
        page.keyboard.press(key)
        assert page.evaluate("!!document.activeElement.closest('#dialog-backdrop')")
    page.keyboard.press('Escape')
    assert page.evaluate('window.__confirmation') is False
    assert page.evaluate('document.activeElement.id') == 'settings-btn'
    assert not page.locator('#settings-btn').evaluate('element => element.inert')


def test_concurrent_confirmations_are_serialized(viewer):
    page = viewer({})
    page.evaluate("""async () => {
      const {confirmDialog} = await import('./js/ui/dialogs.js');
      window.__answers = Promise.all([confirmDialog('First'), confirmDialog('Second')]);
    }""")
    assert page.locator('#dialog-message').inner_text() == 'First'
    page.locator('#dialog-ok').click()
    assert page.locator('#dialog-message').inner_text() == 'Second'
    page.locator('#dialog-cancel').click()
    assert page.evaluate('window.__answers') == [True, False]


def test_queued_dialog_precedes_dialog_opened_by_a_continuation(viewer):
    page = viewer({})
    page.evaluate("""async () => {
      const {confirmDialog} = await import('./js/ui/dialogs.js');
      const first = confirmDialog('First').then(() => confirmDialog('Third'));
      window.__answers = Promise.all([first, confirmDialog('Second')]);
    }""")
    for message in ('First', 'Second', 'Third'):
        assert page.locator('#dialog-message').inner_text() == message
        page.locator('#dialog-ok').click()
    assert page.evaluate('window.__answers') == [True, True]


def test_environment_tabs_clear_resized_docks(viewer):
    page = viewer({'fixture-01': model_payload()})
    open_model(page, 'fixture-01')
    wait_loaded(page)
    page.set_viewport_size({'width': 900, 'height': 600})
    page.locator('#left-dock-resizer').focus()
    page.keyboard.press('End')
    page.locator('#right-dock-resizer').focus()
    page.keyboard.press('End')
    page.wait_for_function("""() => {
      const env = document.querySelector('#environment-panel').getBoundingClientRect();
      const left = document.querySelector('#left-dock').getBoundingClientRect();
      const right = document.querySelector('#right-dock').getBoundingClientRect();
      return (env.left >= left.right && env.right <= right.left) ||
        (env.bottom <= left.top && env.bottom <= right.top);
    }""")
    last = page.locator('#environment-panel [role=tab]').last
    last.focus()
    assert last.evaluate("""element => {
      const tab = element.getBoundingClientRect(), strip = element.parentElement.getBoundingClientRect();
      return tab.left >= strip.left - 1 && tab.right <= strip.right + 1;
    }""")
    page.locator('.mesh-name').first.focus()
    page.keyboard.press('Enter')
    page.locator('#inspector-tab').click()
    page.wait_for_function("""() => {
      const dock = document.querySelector('#right-dock').getBoundingClientRect();
      const toolbar = document.querySelector('#tool-panel').getBoundingClientRect();
      return dock.right <= toolbar.left || dock.left >= toolbar.right || dock.bottom <= toolbar.top;
    }""")
