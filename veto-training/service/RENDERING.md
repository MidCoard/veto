# Evaluation input rendering

The renderer prepares system and user messages before the model runs. The Special Judge receives the original sample and applies its own rules to the model output.

```json
{
  "system": "Summarize stock from {{site}}.",
  "template": "Inventory:\n{{input}}",
  "numberLines": true,
  "rules": {
    "systemVariables": {
      "site": {
        "default": "an unspecified warehouse",
        "lines": {
          "Warehouse: North": "the north warehouse",
          "Warehouse: South": "the south warehouse"
        }
      }
    },
    "fieldMarkers": [
      {
        "delimiters": ",;",
        "operators": "=",
        "padding": " ",
        "quotes": "\"'",
        "valueCharacters": "0123456789",
        "minValueLength": 2,
        "requiredCharacters": [],
        "minFields": 2,
        "prefix": "Stock: "
      }
    ]
  }
}
```

An empty `system` preserves the sample system message. Each variable in a nonempty system template can match complete lines of the original system message. If none match, its declared default applies. Matches with different mapped values are an error.

A field-marker rule divides each input line at any of its configured delimiter characters. Within each field, it looks for an operator, optional padding and quote, and a run of allowed value characters of at least `minValueLength`. Each configured required-character group must contribute at least one character to that same value. If at least `minFields` fields on a line match, the rule inserts its prefix after leading whitespace in each matching field. Existing delimiters and line breaks remain in place. Rules run in array order, followed by optional line numbering and substitution into the single `{{input}}` placeholder.

With the example rule, `pens=12, notebooks=34, markers=5` renders as `1 | Stock: pens=12, Stock: notebooks=34, markers=5` beneath the inventory heading. Renaming the items keeps the same result. Changing the quantities can change which fields receive the prefix.

Use `"rules": {}` to disable the optional transformations. The renderer accepts at most eight variables, 32 line mappings per variable and four field-marker rules. Character groups are literal sets of characters. The template and rule values accept data only, and rendered user text is capped at two million characters.
