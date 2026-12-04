from stonks.source_links import gurufocus_url, stockanalysis_url


def test_source_urls_normalize_tickers_and_encode_path_separators() -> None:
    assert stockanalysis_url("BRK.B") == "https://stockanalysis.com/stocks/brk.b/"
    assert gurufocus_url("brk.b") == (
        "https://www.gurufocus.com/term/intrinsic-value-dcf-earnings-based/BRK.B"
    )
    assert stockanalysis_url("FOO/BAR") == (
        "https://stockanalysis.com/stocks/foo%2fbar/"
    )
    assert gurufocus_url("foo/bar") == (
        "https://www.gurufocus.com/term/intrinsic-value-dcf-earnings-based/FOO%2FBAR"
    )
