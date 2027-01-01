"""Surfaces: the new agents are known to every shared table.

Adding an agent means it must appear in the name map, both palettes, the event
unit map and the Win32 agent index; otherwise the dashboard, tray and panel
fall back to a generic label or crash on an unknown key.
"""
import ast
import base64
from pathlib import Path
import struct
import unittest
import zlib

from tl.icons import AGENT_ICONS
from tl.report import AGENT_NAMES

ROOT = Path(__file__).resolve().parents[1]


def source_tree(module):
    return ast.parse((ROOT / 'tl' / f'{module}.py').read_text(encoding='utf-8'))


def literal_assignment(tree, name):
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and any(
                isinstance(target, ast.Name) and target.id == name
                for target in node.targets):
            return ast.literal_eval(node.value)
    raise AssertionError(f'missing assignment: {name}')


class TestSurfaces(unittest.TestCase):
    def test_names(self):
        self.assertEqual(AGENT_NAMES, {
            'codex': 'Codex', 'hermes': 'Hermes', 'opencode': 'OpenCode',
            'zcode': 'ZCode', 'claude': 'Claude Code', 'deepseek': 'DeepSeek',
            'gemini': 'Gemini CLI', 'qwen': 'Qwen Code', 'pi': 'Pi',
            'goose': 'Goose', 'continue': 'Continue', 'cline': 'Cline',
            'roo': 'Roo Code', 'sdk': 'SDK / custom',
        })

    def test_palettes_cover_all_agents_with_distinct_colors(self):
        # Read these literals without requiring a display or native bindings.
        tree = source_tree('plots')
        for name in ('DARK', 'LIGHT'):
            palette = literal_assignment(tree, name)
            colors = []
            for agent in AGENT_NAMES:
                with self.subTest(palette=name, agent=agent):
                    self.assertIn(agent, palette)
                    self.assertRegex(palette[agent], r'^#[0-9a-f]{6}$')
                    colors.append(palette[agent])
            self.assertEqual(len(colors), len(set(colors)))

    def test_event_units(self):
        function = next(node for node in source_tree('ui').body
                        if isinstance(node, ast.FunctionDef)
                        and node.name == 'event_count')
        expected = {agent: ('request', 'requests') for agent in AGENT_NAMES}
        expected.update({'hermes': ('batch', 'batches'),
                         'opencode': ('update', 'updates'),
                         'cline': ('record', 'records'),
                         'roo': ('record', 'records')})
        self.assertEqual(literal_assignment(function, 'units'), expected)
        namespace = {}
        exec(compile(ast.Module(body=[function], type_ignores=[]),
                     'tl/ui.py', 'exec'), namespace)
        event_count = namespace['event_count']
        for agent, (singular, plural) in expected.items():
            with self.subTest(agent=agent):
                self.assertEqual(event_count({'agent': agent, 'events': 1}),
                                 f'1 {singular}')
                self.assertEqual(event_count({'agent': agent, 'events': 1234}),
                                 f'1,234 {plural}')

    def test_windows_agent_indices_cover_all_agents_once(self):
        agents = literal_assignment(source_tree('win32'), 'AGENTS')
        self.assertIsNone(agents[0])
        self.assertEqual(set(agents[1:]), set(AGENT_NAMES))
        self.assertEqual(len(agents), len(AGENT_NAMES) + 1)

    def test_icons_are_valid_32_pixel_pngs_for_every_agent(self):
        self.assertEqual(set(AGENT_ICONS), set(AGENT_NAMES))
        for agent, value in AGENT_ICONS.items():
            with self.subTest(agent=agent):
                png = base64.b64decode(value, validate=True)
                self.assertEqual(png[:8], b'\x89PNG\r\n\x1a\n')
                self.assertEqual(png[8:16], b'\x00\x00\x00\rIHDR')
                self.assertEqual(struct.unpack('>II', png[16:24]), (32, 32))
                offset, compressed, last = 8, bytearray(), None
                while offset < len(png):
                    length = struct.unpack('>I', png[offset:offset + 4])[0]
                    chunk = png[offset + 4:offset + 8 + length]
                    crc = png[offset + 8 + length:offset + 12 + length]
                    self.assertEqual(len(crc), 4)
                    self.assertEqual(zlib.crc32(chunk), struct.unpack('>I', crc)[0])
                    last = chunk[:4]
                    if last == b'IDAT':
                        compressed.extend(chunk[4:])
                    offset += length + 12
                self.assertEqual(offset, len(png))
                self.assertEqual(last, b'IEND')
                self.assertTrue(zlib.decompress(compressed))


if __name__ == '__main__':
    unittest.main()
