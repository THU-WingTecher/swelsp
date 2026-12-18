from swelsp_core.output_format import format_find_refs_error


def test_build_context_diagnostics_survive_cli_formatting():
    for diagnostic in (
        'Reference targets are excluded by the current build configuration: labels_alt.go. Choose an active file or configure the language server build flags/environment.',
        'Cannot determine Go build context for labels.go: command timed out',
    ):
        result = format_find_refs_error({'name_path': 'Labels/Get'}, 'Error executing tool: ValueError - ' + diagnostic)
        assert diagnostic in result
        assert 'internal error' not in result
