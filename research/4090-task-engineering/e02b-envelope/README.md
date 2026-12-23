# Strict JSON response envelope

This offline research checkpoint tests one caller-side framing rule. It accepts a raw answer unchanged or the unchanged payload from a single complete lowercase Markdown JSON fence. The downstream decoder still owns JSON syntax, duplicate keys, task shape, field vocabulary and evidence.

The tests use only invented labels and examples. From this directory, run:

    python3 -B -m unittest -v

The two-field test consumer illustrates the contract. It needs only the Python standard library and does not call a model or service.
