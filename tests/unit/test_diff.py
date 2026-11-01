from reviewer_ai.github.diff import is_changed_line, parse_changed_files

DIFF = """diff --git a/src/cart.py b/src/cart.py
index 1111111..2222222 100644
--- a/src/cart.py
+++ b/src/cart.py
@@ -8,3 +8,5 @@ def total(items):
     subtotal = sum(items)
-    return subtotal
+    tax = subtotal * 20
+    return subtotal + tax
diff --git a/README.md b/README.md
index 3333333..4444444 100644
--- a/README.md
+++ b/README.md
@@ -1 +1,2 @@
 # Demo
+New documentation
"""


def test_parse_changed_files_extracts_only_new_side_lines() -> None:
    changed = parse_changed_files(DIFF)

    assert [item.path for item in changed] == ["src/cart.py", "README.md"]
    assert [(line.line, line.content) for line in changed[0].added_lines] == [
        (9, "    tax = subtotal * 20"),
        (10, "    return subtotal + tax"),
    ]
    assert is_changed_line(changed, "src/cart.py", 9)
    assert not is_changed_line(changed, "src/cart.py", 8)


def test_parse_changed_files_handles_deleted_file() -> None:
    diff = """diff --git a/gone.py b/gone.py
--- a/gone.py
+++ /dev/null
@@ -1 +0,0 @@
-print('gone')
"""

    assert parse_changed_files(diff) == []


def test_added_increment_expression_is_not_a_file_header() -> None:
    diff = """diff --git a/main.cpp b/main.cpp
--- /dev/null
+++ b/main.cpp
@@ -0,0 +1,3 @@
+++counter;
+++ expression;
+return counter;
"""
    changed = parse_changed_files(diff)

    assert len(changed) == 1
    assert [(line.line, line.content) for line in changed[0].added_lines] == [
        (1, "++counter;"),
        (2, "++ expression;"),
        (3, "return counter;"),
    ]
