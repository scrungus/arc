# Record lookup

Python 3.11+, standard library only. Index(records) receives a list of (key, value)
integer pairs sorted by key. get(key) returns the first value for a key in input
order, or None for an absent key. Keep the input unchanged. Callers can discard
the input immediately after construction. Only index.py is editable.

Run python3 -B test_index.py from this directory.
