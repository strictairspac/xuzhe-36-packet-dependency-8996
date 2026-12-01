SAMPLE = {
    "replay_ticket": "KILN-SHIFT-1129",
    "baseline_sequence": 100,
    "workers": 3,
    "preserve_commit_order": True,
    "window_ms": 110,
    "transactions": [
        {"sequence_number": 101, "last_committed": 100, "apply_ms": 55, "kiln_accounts": ["KILN-5"]},
        {"sequence_number": 102, "last_committed": 100, "apply_ms": 10, "kiln_accounts": ["KILN-7"]},
        {"sequence_number": 103, "last_committed": 100, "apply_ms": 30, "kiln_accounts": ["KILN-9"]},
        {"sequence_number": 104, "last_committed": 100, "apply_ms": 40, "kiln_accounts": ["KILN-7"]},
        {"sequence_number": 105, "last_committed": 103, "apply_ms": 25, "kiln_accounts": ["KILN-5", "KILN-9"]},
        {"sequence_number": 106, "last_committed": 104, "apply_ms": 5, "kiln_accounts": ["KILN-7"]},
    ],
}
