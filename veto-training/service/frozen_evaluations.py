"""Read immutable pre-recipe evidence. New evaluations never use this format."""


def import_counts(row):
    """Retain historical hit counts and validate their former breakdown."""
    equivalent = row["equivalent"]
    if type(equivalent) is not int or not 0 <= equivalent <= row["hit"]:
        raise ValueError("Invalid archived match counts")
    row["checkErrors"] = row["boundaryErrors"]
    if "observation" in row:
        seen = 0
        for turn in row["observation"]["turns"]:
            for call in turn["calls"]:
                if call["error"] == "boundary":
                    call["error"] = "invalid"
                if call["outcome"] == "equivalent":
                    seen += 1
                    call["outcome"] = "hit"
        if seen > equivalent or (not row["observation"]["truncated"] and seen != equivalent):
            raise ValueError("Inconsistent archived matches")
