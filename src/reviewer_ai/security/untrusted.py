from secrets import token_hex


def delimit_untrusted(label: str, content: str) -> str:
    """Wrap untrusted text in a nonce-bearing data boundary.

    The nonce prevents PR content from reliably forging the closing marker. A collision is
    checked anyway so the boundary remains unambiguous.
    """

    normalized_label = "_".join(label.upper().split())
    while True:
        nonce = token_hex(12)
        end_marker = f"END_UNTRUSTED_{normalized_label}_{nonce}"
        if end_marker not in content:
            break
    start_marker = f"BEGIN_UNTRUSTED_{normalized_label}_{nonce}"
    return f"{start_marker}\n{content}\n{end_marker}"
