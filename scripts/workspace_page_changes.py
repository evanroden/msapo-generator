"""Opening a page shows that page alone, under its own name, laid out from its first frame (#1529).

Reads every drawn frame while the ordinary controls change the page, on
synthetic forms only. Nothing in this file stands for a real device.
"""
from __future__ import annotations

import re

LOOK = """pages => {
  const shown = node => {
    const box = node.getBoundingClientRect();
    if (!box.width || !box.height) return false;
    for (let parent = node; parent; parent = parent.parentElement) {
      const style = getComputedStyle(parent);
      if (style.display === 'none' || style.visibility === 'hidden') return false;
    }
    return true;
  };
  const key = node => [...node.classList].find(name => name.startsWith('st-key-'));
  const words = node => (node.getAttribute('aria-label') || node.textContent).trim().replace(/\\s+/g, ' ').slice(0, 60);
  const read = () => {
    const picker = [...document.querySelectorAll('input[role="combobox"]')].find(node =>
      /^(Report|Form) page$/.test(node.getAttribute('aria-label')) && shown(node));
    const open = [...document.querySelectorAll(pages)].filter(shown);
    const page = open[open.length - 1];
    const find = selector => page ? [...page.querySelectorAll(selector)].filter(shown) : [];
    const columns = find('[data-testid="stColumn"]').filter(node =>
      node.querySelector('[class*="st-key-epc_edit_"], [class*="st-key-epc_reference_"]'));
    return {name: picker?.value ?? null, pages: open.map(key),
      controls: find('h2, h3, input, textarea, button, summary').map(words).filter(Boolean),
      // Only a section that has both of its columns can be laid out.
      columns: page?.querySelector('[class*="st-key-epc_edit_"]') && page.querySelector('[class*="st-key-epc_reference_"]') ?
        columns.map(node => Math.round(node.getBoundingClientRect().width)) : null};
  };
  const watch = window.__epcPageFrames = {frames: [], changed: 0};
  const look = () => {
    if (window.__epcPageFrames !== watch) return;
    const now = read();
    if (JSON.stringify(now) !== JSON.stringify(watch.frames[watch.frames.length - 1])) {
      watch.frames.push(now); watch.changed = performance.now();
    }
    requestAnimationFrame(look);
  };
  look();
}"""

CHANGED = """() => {
  const {frames, changed} = window.__epcPageFrames;
  return frames[frames.length - 1].name !== frames[0].name && performance.now() - changed > 700 &&
    document.querySelector('[data-testid="stApp"]')?.getAttribute('data-test-script-state') === 'notRunning';
}"""


# How much room the picker and its opened list leave for each page's whole name.
NAMES = """() => {
  const shown = node => node.getClientRects().length > 0;
  const picker = [...document.querySelectorAll('input[role="combobox"]')].find(node =>
    /^(Report|Form) page$/.test(node.getAttribute('aria-label')) && shown(node));
  const style = getComputedStyle(picker), pen = document.createElement('canvas').getContext('2d');
  pen.font = `${style.fontWeight} ${style.fontSize} ${style.fontFamily}`;
  const room = picker.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight);
  return [...document.querySelectorAll('[role="option"]')].filter(shown).map(option => {
    const words = document.createRange(); words.selectNodeContents(option);
    const name = option.innerText.trim();
    return {name, needs: Math.ceil(pen.measureText(name).width), room: Math.floor(room),
      listed: words.getBoundingClientRect().right <= option.getBoundingClientRect().right + 1};
  });
}"""


def names_are_readable(page, sizes):
    """Each page's whole name fits its picker, and always the opened list (#1529).

    ``sizes`` names the widths and heights, and whether the closed picker is
    asked too: a native text field cannot wrap the longest name on a phone.
    """
    seen = {}
    for width, height, closed in sizes:
        page.set_viewport_size({'width': width, 'height': height})
        page.wait_for_function("""() => document.querySelector('[data-testid="stApp"]')
            ?.getAttribute('data-test-script-state') === 'notRunning'""", timeout=60000)
        picker = page.get_by_role('combobox', name=re.compile('^(Report|Form) page$')).first  # one above, one below
        picker.click()
        page.get_by_role('option').first.wait_for()
        names = page.evaluate(NAMES)
        page.keyboard.press('Escape')
        cut = [name for name in names if not name['listed'] or (closed and name['needs'] > name['room'])]
        assert names and not cut, f'Names cut off at {width}x{height}: {cut}'
        seen[f'{width}x{height}'] = {'names': len(names), 'widest': max(name['needs'] for name in names),
                                     'room': names[0]['room']}
    return seen


def judge(frames):
    """What was wrong in the frames of one page change; the last one is the settled page."""
    before, after, wrong = frames[0], frames[-1], []
    names = [frame['name'] for frame in frames]
    if any(name != after['name'] for name in names[names.index(after['name']):]):
        wrong.append(f'the name went back: {names}')
    together = [frame['pages'] for frame in frames if len(frame['pages']) > 1]
    if together:
        wrong.append(f'two pages at once: {together[0]}')
    departed = set(before['controls']) - set(after['controls'])
    opened = [frame for frame in frames if frame['pages'] == after['pages']]
    left = sorted(set().union(*(departed.intersection(frame['controls']) for frame in opened)))
    if left:
        wrong.append(f'left from the page before: {left}')
    columns = [frame['columns'] for frame in opened if frame['columns']]
    if any(widths != after['columns'] for widths in columns):
        wrong.append(f'the columns moved: {columns}')
    return wrong


def open_alone(page, pages, turns):
    """Take each turn and read all its frames. ``pages`` selects the page containers."""
    seen = {}
    for title, turn in turns:
        page.evaluate(LOOK, pages)
        turn()
        page.wait_for_function(CHANGED, timeout=60000)
        frames = page.evaluate('() => window.__epcPageFrames.frames')
        page.evaluate('() => {window.__epcPageFrames = null}')
        wrong = judge(frames)
        assert not wrong, f'{title}: ' + '; '.join(wrong)
        seen[title] = {'frames': len(frames), 'without_a_page': sum(not frame['pages'] for frame in frames)}
    return seen
