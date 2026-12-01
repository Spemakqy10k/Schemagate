

def test_records_matches_lines_on_disk(tmp_path):
    """The invariant an operator cares about: the counter equals the file."""
    path = tmp_path / "audit.jsonl"
    log = AuditLog(path)
    for i in range(7):
        log.record({"tool": "select_schema", "args": {"q": i}, "ok": True})
    assert log.stats["records"] == len(path.read_text().splitlines())
