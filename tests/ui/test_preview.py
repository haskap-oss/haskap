# tests/ui/test_preview.py
# Purpose: Checks Preview artifact tabs/groups/versions, markup, crops, resolved elements and phone layout.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import pytest

from harness.runtime import confine
from tests.journeys.test_ui_journey import CAN, CHROME, WHY
from tests.ui.test_workflow_pages import _page

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here"),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]


def test_preview_tabs_versions_markup_and_phone_layout(journey, tmp_path):
    page = _page(journey, tmp_path)
    try:
        page.size(390, 844)
        got = page.js("""const lv = {run_id: 'preview-test', running: false, preview: {
          revision: 1, person_review: {state: 'pending'}, findings: [{agent: 'inspector', verdict: 'fixed', text: 'Banner fixed.'}],
          artifacts: [
            {id: 'a1', name: 'model.svg', kind: 'diagram', media: 'image/svg+xml', anchor: 'drawing', live: true,
             from: '', follows: false, step: 'draft', agent: 'Illustrator', latest_version: 2,
             versions: [{version: 1, step: 'draft', store: 'a1.svg'}, {version: 2, step: 'final', store: 'a1.svg'}],
             element_map: [{id: 'cnn', label: 'CNN · 4 conv', box: [10, 10, 200, 200]}]},
            {id: 'a2', name: 'paper.pdf', kind: 'paper', media: 'application/pdf', anchor: 'drawing', live: true,
             from: 'a1', follows: true, step: 'author', agent: 'Author', latest_version: 2,
             versions: [{version: 1, step: 'draft', store: 'paper.pdf'}, {version: 2, step: 'final', store: 'paper.pdf'}]
          }], annotations: [{id: 'n1', text: 'Existing note', author: 'owner', status: 'draft',
                            anchors: [{artifact: 'a1', version: 1, kind: 'drawing'}]}]}};
          const root = previewPanel(lv); root.id = 'preview-test-root'; document.getElementById('chat').append(root);
          await until(() => root.querySelector('.preview-atab'), 10000);
          const tabs = [...root.querySelectorAll('.preview-atab')];
          const group = root.querySelector('.preview-agroup-label');
          const slider = root.querySelector('.preview-version input[type=range]'); slider.value = 1;
          slider.dispatchEvent(new Event('input', {bubbles: true}));
          await until(() => root.querySelector('.preview-marks'), 5000);
          const pen = [...root.querySelectorAll('.preview-tools button')].find(b => b.textContent === 'Pen');
          pen.click();
          await previewDraw(previewStates.get('preview-test'));
          const svg = root.querySelector('.preview-marks'), rect = svg.getBoundingClientRect();
          const opts = {bubbles: true, pointerId: 1, clientX: rect.left + 20, clientY: rect.top + 20};
          svg.dispatchEvent(new PointerEvent('pointerdown', opts));
          svg.dispatchEvent(new PointerEvent('pointermove', {...opts, clientX: rect.left + 120, clientY: rect.top + 120}));
          svg.dispatchEvent(new PointerEvent('pointerup', {...opts, clientX: rect.left + 120, clientY: rect.top + 120}));
          await new Promise(r => setTimeout(r, 50));
          return {tabs: tabs.map(t => t.textContent), closeButtons: root.querySelectorAll('.preview-atab .close').length,
            group: group ? group.textContent : '', slider: root.querySelector('.preview-version input').value,
            crop: (root.querySelector('.preview-crop') || {}).textContent || '',
            resolved: root.querySelector('.preview-notes').innerText,
            finding: root.querySelector('.preview-finding').innerText,
            sendBack: [...root.querySelectorAll('.preview-notes button')].some(b => b.textContent.startsWith('Send back')),
            overflow: document.documentElement.scrollWidth > innerWidth};""")
        assert "debug" not in got, got.get("debug", "")[:2000]
        assert got["closeButtons"] == 0
        assert got["tabs"] == ["SVGmodel.svg", "PDFpaper.pdf"]
        assert got["group"] == "model · 2"
        assert got["slider"] == "1"
        assert "Crop" in got["crop"] and "×" in got["crop"]
        assert "Points at: CNN · 4 conv" in got["resolved"]
        assert "Existing note" in got["resolved"] and "Banner fixed." in got["finding"]
        assert got["sendBack"] is True
        assert got["overflow"] is False
        assert page.errors == []
    finally:
        page.close()


def test_preview_nested_parts_follower_versions_keyboard_markup_and_toast(journey, tmp_path):
    page = _page(journey, tmp_path)
    try:
        got = page.js("""const lv = {run_id: 'preview-parts', running: false, preview: {
          person_review: {state: 'pending'}, status: 'awaiting_review', findings: [], annotations: [],
          artifacts: [
            {id: 'model', name: 'enclosure.step', kind: 'cad-model', media: 'model/step', anchor: 'part', live: true,
             from: '', follows: false, step: 'build', agent: 'CAD Builder', latest_version: 2,
             versions: [
               {version: 1, step: 'build', viewer: '', parts: [{name: 'base', kind: 'part', parent: 'cover'}, {name: 'cover', kind: 'assembly', parent: 'enclosure', children: ['base']}]},
               {version: 2, step: 'repair', viewer: '', parts: [{name: 'base', kind: 'part', parent: 'cover'}, {name: 'cover', kind: 'assembly', parent: 'enclosure', children: ['base']}]}
             ]},
            {id: 'drawing', name: 'enclosure.svg', kind: 'cad-drawing', media: 'image/svg+xml', anchor: 'drawing', live: true,
             from: 'model', follows: true, step: 'draw', agent: 'Haskap', latest_version: 2, element_map: [],
             versions: [{version: 1, step: 'draw', source_version: 1, store: 'drawing.svg'}, {version: 2, step: 'draw', source_version: 2, store: 'drawing.svg'}]}
          ]}};
          const root = previewPanel(lv); root.id = 'preview-parts-root'; document.getElementById('chat').append(root);
          await until(() => root.querySelector('.preview-agroup-label'), 10000);
          root.querySelector('[data-part="unused"]');
          const into = [...root.querySelectorAll('button')].find(b => b.textContent === 'Step into cover'); into.click();
          await until(() => root.querySelector('.preview-selected input'), 5000);
          root.querySelector('.preview-selected input').click();
          await until(() => [...root.querySelectorAll('button')].some(b => b.textContent === 'Back'), 5000);
          const back = [...root.querySelectorAll('button')].find(b => b.textContent === 'Back'); back.click();
          await until(() => [...root.querySelectorAll('button')].some(b => b.textContent === 'Step into cover'), 5000);
          [...root.querySelectorAll('.preview-selected label')].find(l => l.textContent === 'cover').querySelector('input').click();
          await until(() => root.querySelector('.preview-linked'), 5000);
          const selected = root.querySelector('.preview-linked').textContent;
          const sourceSlider = root.querySelector('.preview-version input'); sourceSlider.value = 1;
          sourceSlider.dispatchEvent(new Event('input', {bubbles: true}));
          await until(() => root.querySelector('.preview-version input').value === '1', 5000);
          const tabs = [...root.querySelectorAll('.preview-atab')]; tabs[1].click();
          await until(() => root.querySelector('.preview-marks'), 5000);
          const followed = previewStates.get('preview-parts').versions.drawing;
          const svg = root.querySelector('.preview-marks'); svg.focus();
          svg.dispatchEvent(new KeyboardEvent('keydown', {key: ' ', bubbles: true}));
          svg.dispatchEvent(new KeyboardEvent('keydown', {key: 'ArrowRight', bubbles: true}));
          svg.dispatchEvent(new KeyboardEvent('keydown', {key: ' ', bubbles: true}));
          await until(() => previewStates.get('preview-parts').marks.length === 1, 5000);
          svg.dispatchEvent(new KeyboardEvent('keydown', {key: 'z', ctrlKey: true, bubbles: true}));
          await until(() => previewStates.get('preview-parts').marks.length === 0, 5000);
          previewToast('Test toast', () => {});
          const toast = document.querySelector('#toasts .toast'); toast.dispatchEvent(new PointerEvent('pointerenter', {bubbles: true}));
          return {selected, followed, marks: previewStates.get('preview-parts').marks.length,
                  held: toast.classList.contains('held'), toastText: toast.innerText,
                  crop: root.querySelector('.preview-crop') !== null};""")
        assert got["selected"] == "Selected: base, cover", got
        assert got["followed"] == 1
        assert got["marks"] == 0
        assert got["held"] is True and "Undo" in got["toastText"]
        assert page.errors == []
    finally:
        page.close()
