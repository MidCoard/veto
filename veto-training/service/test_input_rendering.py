from copy import deepcopy
import json
from pathlib import Path
import unittest

from input_rendering import render, validate


PRESETS = json.loads((Path(__file__).resolve().parents[2] / "config/input-renderers.json").read_text(encoding="utf-8"))
DEFAULT = {"system": "", "template": "{{input}}", "numberLines": False, "rules": {}}
INVENTORY_MARKER = {
    "delimiters": "；,", "operators": "=", "padding": " ", "quotes": '"',
    "valueCharacters": "0123456789", "minValueLength": 2,
    "requiredCharacters": ["13579"], "minFields": 2, "prefix": "Stock: ",
}


class InputRenderingTest(unittest.TestCase):
    def test_plain_input_is_literal(self):
        source = "{{input}}\r\n{% text %}\r"
        self.assertEqual(render(source, "Original system", DEFAULT), ("Original system", source))

    def test_inventory_rule_depends_on_configured_syntax_and_values(self):
        renderer = dict(DEFAULT, template="Input:\n{{input}}", numberLines=True,
                        rules={"fieldMarkers": [INVENTORY_MARKER]})
        self.assertEqual(render('pens= "13"； bags=57, books=42\r\n', "", renderer),
                         ("", 'Input:\n1 | Stock: pens= "13"； Stock: bags=57, books=42\r\n2 | '))
        self.assertEqual(render('red= "13"； blue=57, green=42\r\n', "", renderer),
                         ("", 'Input:\n1 | Stock: red= "13"； Stock: blue=57, green=42\r\n2 | '))
        self.assertEqual(render('pens= "24"； bags=57, books=42\r\n', "", renderer),
                         ("", 'Input:\n1 | pens= "24"； bags=57, books=42\r\n2 | '))

    def test_system_variables_only_use_complete_old_system_lines(self):
        renderer = dict(DEFAULT, system="Warehouse {{site}}", rules={"systemVariables": {
            "site": {"default": "unknown", "lines": {"Site A": "north", "Site B": "south", "N": "north"}},
        }})
        self.assertEqual(render("Site B", "Site AA", renderer), ("Warehouse unknown", "Site B"))
        self.assertEqual(render("Site B", "Intro\r\nSite A\rN\nOutro", renderer), ("Warehouse north", "Site B"))
        with self.assertRaises(ValueError):
            render("Site A", "Site A\nSite B", renderer)

    def test_mapping_and_marker_lists_follow_the_supplied_rules(self):
        variables = {f"v{i}": {"default": "-", "lines": {str(j): str(j) for j in range(33)}}
                     for i in range(9)}
        rules = dict(systemVariables=variables,
                     fieldMarkers=[dict(INVENTORY_MARKER, minFields=65)] * 4 + [INVENTORY_MARKER])
        renderer = dict(DEFAULT, system=" ".join("{{" + k + "}}" for k in variables), rules=rules)
        self.assertEqual((" ".join(["32"] * 9), "Stock: a=31,Stock: b=13"),
                         render("a=31,b=13", "32", renderer))

    def test_templates_and_rules_reject_unsupported_or_unbounded_configuration(self):
        for renderer in (
                dict(DEFAULT, template="{{input}} {{another}}"),
                dict(DEFAULT, system="{% run %}"),
                dict(DEFAULT, rules={"fieldMarkers": [None]}),
                dict(DEFAULT, rules={"fieldMarkers": [dict(INVENTORY_MARKER, padding="0")]}),
                dict(DEFAULT, rules={"fieldMarkers": [dict(INVENTORY_MARKER, minValueLength=True)]}),
                dict(DEFAULT, rules={"fieldMarkers": [dict(INVENTORY_MARKER, requiredCharacters=["a"])]}),
                dict(DEFAULT, rules={"systemVariables": {"unused": {"lines": {}, "default": ""}}}),
        ):
            with self.subTest(renderer=renderer), self.assertRaises(ValueError):
                validate(renderer)

    def test_both_presets_preserve_system_source_line_breaks_and_field_markers(self):
        source = ' first="aBc000000000"；second： aBc111111111 | third=ALLUPPER0000\r\nnext\r'
        expected = {
            "four-field-location": '1 |  Authentication credentials: first="aBc000000000"；'
                                   'Authentication credentials: second： aBc111111111 | third=ALLUPPER0000\r\n'
                                   '2 | next\r3 | ',
            "four-field-identification": '1 | ' + source.partition("\r\n")[0] + '\r\n2 | next\r3 | ',
        }
        for name, preset in PRESETS.items():
            system, user = render(source, "The host-attributed source is tool result.", deepcopy(preset))
            self.assertEqual(system, preset["system"].replace("{{origin}}", "tool result"))
            self.assertEqual(user, preset["template"].replace("{{input}}", expected[name]))


if __name__ == "__main__":
    unittest.main()
