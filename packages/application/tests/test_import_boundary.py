import ast
from pathlib import Path

FORBIDDEN_IMPORT_TOKENS = (
    "sqlite3",
    "kotekomi_adapters",
)


def test_application_layer_imports_no_adapter_or_sqlite_packages() -> None:
    source_root = Path(__file__).resolve().parents[1] / "src" / "kotekomi_application"
    python_files = sorted(source_root.rglob("*.py"))

    assert python_files
    for path in python_files:
        text = path.read_text()
        for token in FORBIDDEN_IMPORT_TOKENS:
            assert f"import {token}" not in text
            assert f"from {token}" not in text


def test_deterministic_event_route_has_one_grep_discoverable_command_path() -> None:
    """Trace ingest to its route and committed identity and graph read owners."""
    packages = Path(__file__).resolve().parents[2]
    roots = (
        packages / "application" / "src" / "kotekomi_application",
        packages / "pipelines" / "src" / "kotekomi_pipelines",
    )
    declarations: dict[str, list[ast.FunctionDef | ast.AsyncFunctionDef]] = {}
    named_owners: list[tuple[ast.ClassDef, ast.FunctionDef]] = []
    for root in roots:
        for path in root.rglob("*.py"):
            for node in ast.parse(path.read_text()).body:
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    if not any(
                        ast.unparse(decorator) == "overload" for decorator in node.decorator_list
                    ):
                        declarations.setdefault(node.name, []).append(node)
                elif isinstance(node, ast.ClassDef):
                    named_owners.extend(
                        (node, method)
                        for method in node.body
                        if isinstance(method, ast.FunctionDef)
                        and method.name == "named_source_context_packet"
                    )

    def owner(name: str) -> ast.FunctionDef | ast.AsyncFunctionDef:
        matches = declarations.get(name, [])
        assert len(matches) == 1, f"{name} must have exactly one discoverable definition."
        return matches[0]

    def calls(caller: str, callee: str) -> None:
        assert any(
            isinstance(node, ast.Call)
            and (
                isinstance(node.func, ast.Name)
                and node.func.id == callee
                or isinstance(node.func, ast.Attribute)
                and node.func.attr == callee
            )
            for node in ast.walk(owner(caller))
        ), f"Follow {caller} to its actual {callee} call."

    cli = ast.parse((roots[1] / "cli.py").read_text())
    ingest_branches = [
        node
        for node in ast.walk(cli)
        if isinstance(node, ast.If) and ast.unparse(node.test) == "args.command == 'ingest'"
    ]
    assert len(ingest_branches) == 1, "The ingest command must have one discoverable dispatch."
    assert any(
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "run_ingestion_workflow"
        for statement in ingest_branches[0].body
        for node in ast.walk(statement)
    ), "Follow ingest dispatch to its real run_ingestion_workflow call."
    assert any(
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "run_ingestion_workflow"
        and any(
            kw.arg == "named_source_context_requested"
            and ast.unparse(kw.value) == "args.named_source_context"
            for kw in node.keywords
        )
        for statement in ingest_branches[0].body
        for node in ast.walk(statement)
    ), "Follow the qualification flag through the actual ingest dispatch."
    assert any(
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "main"
        and any(
            kw.arg == "supervise_ingest" and ast.unparse(kw.value) == "True" for kw in node.keywords
        )
        for node in ast.walk(owner("entrypoint"))
    ), "The installed console must select the surviving ingestion supervisor."
    assert any(
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "run_supervised_ingestion"
        and any(
            kw.arg == "named_source_context_requested"
            and ast.unparse(kw.value) == "args.named_source_context"
            for kw in node.keywords
        )
        for node in ast.walk(ingest_branches[0])
    ), "Follow the installed ingest command and its flag to the shared supervisor."
    calls("run_supervised_ingestion", "IngestionProcess")
    calls("run_ingestion_worker", "run_ingestion_workflow")
    calls("run_ingestion_workflow", "compose_ingested_run")
    calls("compose_ingested_run", "record_initial_paragraph_holds")
    calls("record_initial_paragraph_holds", "validate_constituent_inventory_inputs")
    calls("_build_event_review_context", "build_constituent_candidate_inventory")
    calls("_build_event_review_context", "supporting_verb_spans")
    calls("_compose_review_packet", "compose_ingested_event")
    calls("compose_ingested_event", "compose_event_from_resolution")
    calls("build_constituent_candidate_inventory", "validate_constituent_inventory_inputs")
    assert not declarations.get("compose_paragraph_events"), (
        "Retire the unreachable reviewed batch route."
    )
    initial = owner("record_initial_paragraph_holds")
    assert not any(
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id in {"compose_ingested_event", "build_constituent_candidate_inventory"}
        for node in ast.walk(initial)
    ), "Initial capture holds must not perform reviewed composition."
    assert not any(
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "sqlite_ledger_transaction"
        for node in ast.walk(owner("compose_ingested_run"))
    ), "Initial hold persistence has no Ledger writes."
    calls("run_ingestion_workflow", "build_linguistic_analyzer")
    resources = ast.parse((roots[1] / "hybrid_document_ingestion.py").read_text())
    analyzer_properties = [
        method
        for cls in resources.body
        if isinstance(cls, ast.ClassDef) and cls.name == "_RuntimeResources"
        for method in cls.body
        if isinstance(method, ast.FunctionDef) and method.name == "linguistic_analyzer"
    ]
    assert len(analyzer_properties) == 1
    assert any(
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "build_linguistic_analyzer"
        for node in ast.walk(analyzer_properties[0])
    ), "Both source analysis consumers must use the same configured analyzer owner."
    assert any(
        isinstance(node, ast.Call) and ast.unparse(node.func) == "faulthandler.enable"
        for node in ast.walk(owner("run_ingestion_worker"))
    ), "Follow the owned ingestion worker to its native failure diagnostic."
    calls("run_ingestion_worker", "close_docling_workers")
    calls("run_ingestion_worker", "arm_post_terminal_diagnostic")
    process_transport = ast.parse(
        (packages / "adapters/src/kotekomi_adapters/ingestion_process.py").read_text()
    )
    for diagnostic_owner in (
        "arm_post_terminal_diagnostic",
        "_report_post_terminal_diagnostic",
        "_owned_child_wait_state",
        "_report_worker_wait_state",
    ):
        assert (
            sum(
                isinstance(node, ast.FunctionDef) and node.name == diagnostic_owner
                for node in process_transport.body
            )
            == 1
        ), f"{diagnostic_owner} must have one discoverable owned-process definition."
    controller_run = [
        method
        for node in process_transport.body
        if isinstance(node, ast.ClassDef) and node.name == "IngestionProcess"
        for method in node.body
        if isinstance(method, ast.FunctionDef) and method.name == "run"
    ]
    assert len(controller_run) == 1
    assert any(
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "_report_post_terminal_diagnostic"
        for node in ast.walk(controller_run[0])
    ), "Follow the real worker supervisor to its diagnostic reader."
    controller_reap = [
        method
        for node in process_transport.body
        if isinstance(node, ast.ClassDef) and node.name == "IngestionProcess"
        for method in node.body
        if isinstance(method, ast.FunctionDef) and method.name == "_reap"
    ]
    assert len(controller_reap) == 1
    assert any(
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "_owned_child_wait_state"
        for node in ast.walk(controller_reap[0])
    ), "Follow the existing worker reaper to its optional owned-child wait sample."

    calls("run_supervised_ingestion", "finalize_stopped_ingestion")
    calls("finalize_stopped_ingestion", "finalize_ingestion_execution")
    calls("finalize_ingestion_execution", "complete_ingestion_run_as_error")
    calls("complete_ingestion_run_as_error", "_complete_terminal_run")
    calls("_complete_terminal_run", "complete_ingestion_run_if_running")

    path = (
        "run_ingestion_workflow",
        "run_user_ingestion",
        "run_hybrid_document_ingestion",
        "_run_paragraph",
        "run_hybrid_event_trigger_preview",
        "_deterministic_event_trigger_decision",
        "deterministic_event_route_evidence",
        "deterministic_event_trigger_reason",
    )
    for caller, callee in zip(path[:-1], path[1:], strict=True):
        calls(caller, callee)
    owner(path[-1])
    calls("_replay_deterministic_event_routes", "deterministic_event_route_evidence")
    calls("_source_route_review_proof", "deterministic_event_route_evidence")
    calls("run_hybrid_document_ingestion", "close_hybrid_document_ingestion")
    calls("close_hybrid_document_ingestion", "build_reconciled_document_proposal_plan")
    calls("close_hybrid_document_ingestion", "submit_reconciled_document_proposal_plan")
    calls("project_qualified_event_subject_links", "_replay_document_plan")
    calls("project_qualified_event_subject_links", "_project_qualified_event_subject_links")
    calls("_project_qualified_event_subject_links", "_validate_reconciled_assertion_parent")
    calls("validate_event_proposals_acceptance", "validate_assertion_publications")
    calls("validate_event_proposal_acceptance", "validate_assertion_publications")
    calls("_run_paragraph", "_prepare_paragraph_mentions")
    calls("_prepare_paragraph_mentions", "run_hybrid_mention_preview")
    calls("run_hybrid_mention_preview", "map_occurrence_selections_to_observations")
    calls("run_hybrid_mention_preview", "fuse_mention_observations")
    calls("run_hybrid_mention_preview", "literal_uri_candidate_exclusions")
    calls("run_hybrid_mention_preview", "reconcile_mention_boundaries")
    calls("literal_uri_candidate_exclusions", "_literal_uri_component_candidates")
    calls("validate_literal_uri_mention_decisions", "_literal_uri_component_candidates")
    calls("literal_uri_candidate_exclusions", "literal_uri_segment_scopes")
    calls("validate_literal_uri_mention_decisions", "literal_uri_segment_scopes")
    calls("build_hybrid_reference_preview", "validate_literal_uri_mention_decisions")
    calls("select_event_entity_mentions", "validate_literal_uri_mention_decisions")
    calls("validate_hybrid_paragraph_receipt", "validate_literal_uri_mention_decisions")
    calls("parse_mention_proposal_output", "_parse_mention_proposal_line")
    calls("run_hybrid_event_semantics_preview", "_specialist_literal_candidate")
    calls("load_hybrid_event_semantics_with_trigger", "_specialist_literal_candidate")
    calls("load_hybrid_event_semantics_with_trigger", "replay_hybrid_event_trigger_lineage")
    calls("run_hybrid_event_semantics_preview", "replay_hybrid_event_trigger_lineage")
    calls("load_hybrid_event_trigger_preview", "replay_hybrid_event_trigger_lineage")
    owner("replay_hybrid_event_trigger_lineage")
    calls("_specialist_literal_candidate", "native_auxiliary_presentation_policy")
    calls("load_hybrid_event_semantics_with_trigger", "_verify_literal_presentation")
    calls("load_hybrid_event_semantics_with_trigger", "_verify_direct_support_execution")
    calls("validate_assertion_publications", "validate_reconciled_assertion_parents")
    calls("validate_reconciled_assertion_parents", "_validate_reconciled_direct_event_assertion")
    calls("validate_assertion_publications", "_validate_standing_fact_publication")
    calls("validate_reconciled_assertion_parents", "_validate_reconciled_standing_fact_parent")
    calls("_validate_reconciled_standing_fact_parent", "_validate_reconciled_assertion_parent")
    calls("_validate_reconciled_direct_event_assertion", "_validate_reconciled_assertion_parent")
    calls("_replay_document_plan", "_replay_document_preview")
    calls("_validate_reconciled_assertion_parent", "_replay_document_preview")
    calls("_replay_document_preview", "build_reconciled_document_proposal_plan")
    calls("load_committed_paragraph_receipts", "load_committed_paragraph_receipt_bindings")
    calls("load_committed_paragraph_receipt_bindings", "_validate_linked_checkpoint")
    calls("_load_linked_checkpoint", "_validate_linked_checkpoint")
    calls("_validate_linked_checkpoint", "validate_hybrid_paragraph_receipt")
    calls("_fold_local_identity_receipts", "prepare")
    calls("_fold_local_identity_receipts", "apply")
    calls("build_document_entity_reconciliation_preview", "entity_mention_evidence")
    calls("build_document_entity_reconciliation_preview", "_graph_identity_name_keys")
    calls("close_hybrid_document_ingestion", "read_graph_identity_reconciliation_authority")
    calls("read_verified_review_source", "read_graph_identity_reconciliation_authority")
    calls("_project_local_identity_authority", "read_graph_identity_reconciliation_authority")
    calls("_load_hybrid_evidence", "read_graph_identity_reconciliation_authority")
    calls("_replay_document_preview", "_replay_graph_identity_authority")
    calls("_replay_graph_identity_authority", "read_graph_identity_reconciliation_authority")
    owner("read_graph_identity_reconciliation_authority")

    calls("accept_identity_occurrence", "build_identity_occurrence_evidence_target")
    calls("_read_legacy_candidate_mappings", "require_committed_document_activity")
    calls("_project_qualified_event_subject_links", "require_committed_document_activity")
    calls("_read_legacy_candidate_mappings", "document_proposed_change_id")
    calls("_document_planned_change", "document_proposed_change_id")
    calls("run_user_ingestion", "pin_accepted_graph_base")
    calls("run_user_ingestion", "commit_authoritative_pdf_capture")
    calls("run_user_ingestion", "close_docling_workers")
    source_branches = [
        node
        for node in ast.walk(cli)
        if isinstance(node, ast.If)
        and ast.unparse(node.test)
        == "args.command == 'source' and args.source_command == 'add-file'"
    ]
    assert len(source_branches) == 1
    assert any(
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "add_source_file"
        for statement in source_branches[0].body
        for node in ast.walk(statement)
    ), "Follow the source add-file command to its actual source capture."
    calls("add_source_file", "commit_authoritative_pdf_capture")
    calls("add_source_file", "DoclingPdfParser")
    calls("ingest_pdf", "parse")
    docling = ast.parse(
        (packages / "adapters/src/kotekomi_adapters/docling_pdf_parser.py").read_text()
    )
    assert (
        sum(
            isinstance(node, ast.FunctionDef) and node.name == "close_docling_workers"
            for node in docling.body
        )
        == 1
    ), "Follow the worker cleanup command to its one cached PDF subprocess owner."
    for node in docling.body:
        if isinstance(node, ast.FunctionDef) and node.name in {
            "_finalize_layout_items",
            "_corroborate_native_furniture",
            "_restore_corroborated_headings",
        }:
            declarations.setdefault(node.name, []).append(node)
    calls("_finalize_layout_items", "_corroborate_native_furniture")
    owner("_corroborate_native_furniture")
    tagged_scope = ast.parse(
        (
            packages / "adapters" / "src" / "kotekomi_adapters" / "docling_pdf_tagged_scope.py"
        ).read_text()
    )
    for node in tagged_scope.body:
        if isinstance(node, ast.FunctionDef) and node.name in {
            "restore_authored_paragraphs",
            "bind_authored_blockquotes",
            "_whole_visible_authored_items",
            "_mark_item_hits",
            "_same_visible_text",
            "_whole_nodes",
        }:
            declarations.setdefault(node.name, []).append(node)
    calls("_finalize_layout_items", "restore_authored_paragraphs")
    calls("restore_authored_paragraphs", "_whole_visible_authored_items")
    calls("_finalize_layout_items", "bind_authored_blockquotes")
    calls("bind_authored_blockquotes", "_whole_visible_authored_items")
    calls("_whole_visible_authored_items", "_mark_item_hits")
    calls("_whole_visible_authored_items", "_same_visible_text")
    calls("_whole_nodes", "_mark_item_hits")
    calls("_whole_nodes", "_same_visible_text")
    (native_parser,) = [
        node
        for node in docling.body
        if isinstance(node, ast.ClassDef) and node.name == "DoclingPdfParser"
    ]
    (native_parse,) = [
        node
        for node in native_parser.body
        if isinstance(node, ast.FunctionDef) and node.name == "_parse_in_process"
    ]
    assert any(
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "_finalize_layout_items"
        for node in ast.walk(native_parse)
    ), "Follow the native PDF parser to the actual layout authority."
    calls("commit_authoritative_pdf_capture", "_reconcile_committed_source_capture")
    calls("commit_authoritative_capture", "_reconcile_committed_source_capture")
    calls("_reconcile_committed_source_capture", "capture_source")
    owner("_reconcile_committed_source_capture")
    calls("commit_authoritative_pdf_capture", "ingest_pdf")
    calls("ingest_pdf", "_read_successful_pdf_result")
    calls("_read_successful_pdf_result", "_retained_pdf_parse_evidence")
    calls("_read_successful_pdf_result", "validate_representation_for_processing_task")
    calls("_read_successful_pdf_result", "_build_pdf_page_accounting")
    calls("_read_successful_pdf_result", "_pdf_representation_provenance")
    calls("_read_successful_pdf_result", "_pdf_representation_artifact_refs")
    calls("ingest_pdf", "_pdf_representation_provenance")
    calls("ingest_pdf", "_pdf_representation_artifact_refs")
    owner("_read_successful_pdf_result")

    calls("ingest_pdf", "_build_pdf_page_accounting")
    calls("ingest_pdf", "_archive_pdf_transformation_payloads")
    calls("_build_pdf_page_accounting", "_pdf_transformation_occurrence_id")
    calls("run_user_ingestion", "start_ingestion_run")
    calls("pin_accepted_graph_base", "build_accepted_graph_base")
    calls("project_working_graph", "load_accepted_graph_base")
    calls("project_working_graph", "_project_local_identity_authority")
    calls("project_local_identities", "_project_local_identity_authority")
    calls("_project_local_identity_authority", "_fold_local_identity_receipts")
    calls("_project_local_identity_authority", "load_committed_paragraph_receipt_bindings")
    calls("_project_local_identity_authority", "_replay_committed_graph_bindings")
    calls("project_working_graph", "read_accepted_graph_head_revision")
    calls("read_accepted_graph_head_revision", "read_current_accepted_graph_base")
    calls("read_verified_review_source", "read_accepted_graph_head_revision")
    calls("_prepared_assertion_evidence_links", "require_assertion_evidence_target")
    calls("build_knowledge_graph_retrieval_state", "_read_knowledge_graph_snapshot")
    calls("_ensure_knowledge_graph_projection", "_read_knowledge_graph_snapshot")
    calls("_read_knowledge_graph_snapshot", "_validate_source_locators")
    calls("_validate_source_locators", "require_assertion_source_locators")
    calls("query_knowledge_graph", "_resolve_assertion_seed")
    calls("_traverse", "_terminal_source_evidence")
    calls("build_ledger_retrieval_units", "require_assertion_source_locators")
    calls("require_assertion_source_locators", "require_assertion_evidence_target")
    calls("run_ingestion_workflow", "compose_ingested_run")
    calls("compose_ingested_run", "replay_whole_paragraph_analysis")
    calls("replay_whole_paragraph_analysis", "event_entity_linguistic_evidence_from_trace")
    calls("replay_whole_paragraph_analysis", "LinguisticAnalysis")
    owner("replay_whole_paragraph_analysis")
    calls("read_held_event_choices", "_held_event_choices_from_evidence")
    calls("read_held_event_choices_batch", "_held_event_choices_from_evidence")
    calls("read_held_event_choices_batch", "load_grouped_paragraphs")
    calls("read_held_event_choices_batch", "_bind_review_evidence")
    calls("run_hybrid_document_ingestion", "open_committed_graph_fold")
    calls("run_hybrid_document_ingestion", "bind_committed_graph_delta")
    calls("run_hybrid_document_ingestion", "read_validated_hybrid_paragraph_receipt")
    calls("run_hybrid_document_ingestion", "read_static_mention_receipt")
    calls("run_hybrid_document_ingestion", "bind_static_mention_receipt")
    calls("read_static_mention_receipt", "_read_bound_hybrid_paragraph_receipt")
    calls("read_static_mention_receipt", "read_validated_hybrid_paragraph_receipt")
    calls("read_static_mention_receipt", "verify_static_mention_execution")
    calls("run_hybrid_document_ingestion", "verify_static_mention_execution")
    calls("validate_hybrid_paragraph_receipt", "verify_hp1_raw_execution_custody")
    calls("run_hybrid_document_ingestion", "named_source_context_packet")
    calls("_run_paragraph", "run_hybrid_reference_preview")
    calls("run_hybrid_reference_preview", "_run_named_source_judgments")
    calls("run_hybrid_document_ingestion", "prepare_late_named_identity")
    calls("run_hybrid_document_ingestion", "run_late_named_source_judgments")
    calls("run_late_named_source_judgments", "_run_named_source_judgments")
    calls("_run_named_source_judgments", "named_source_judgment_targets")
    calls("_run_named_source_judgments", "named_source_context_task_input")
    calls("_run_named_source_judgments", "run_bounded_reference_task")
    calls("verify_named_source_decisions", "verify_named_source_judgment_evidence")
    calls("verify_late_named_source_judgments", "verify_named_source_judgment_evidence")
    calls("verify_named_source_judgment_evidence", "named_source_judgment_targets")
    calls("verify_named_source_judgment_evidence", "named_source_context_task_input")
    calls("named_source_context_task_input", "exact_earlier_named_role_segment")
    owner("exact_earlier_named_role_segment")
    calls("validate_hybrid_paragraph_receipt", "verify_named_source_decisions")
    assert len(named_owners) == 1, "Named source context must have one discoverable fold owner."
    named_fold, named_packet = named_owners[0]
    assert named_fold.name == "CommittedGraphFold"
    assert any(
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "packet"
        for node in ast.walk(named_packet)
    ), "Follow the committed fold to its actual indexed named-source packet builder."
    calls("_run_paragraph", "_prepare_paragraph_mentions")
    calls("_prepare_paragraph_mentions", "run_hybrid_mention_preview")
    calls("run_hybrid_document_ingestion", "build_hybrid_document_coverage_report")
    calls("build_hybrid_document_coverage_report", "list_ingestion_paragraph_checkpoints")
    calls("build_hybrid_document_coverage_report", "_reconcile_hybrid_document_coverage_report")
    calls("read_validated_hybrid_paragraph_receipt", "paragraph_execution_fingerprint")
    calls("build_hybrid_paragraph_receipt", "paragraph_execution_fingerprint")
    calls("read_validated_hybrid_paragraph_receipt", "_read_bound_hybrid_paragraph_receipt")
    calls("_reconcile_hybrid_document_coverage_report", "_read_bound_hybrid_paragraph_receipt")
    calls("_verify_hybrid_document_coverage_report", "_reconcile_hybrid_document_coverage_report")
    calls("close_hybrid_document_ingestion", "list_ingestion_paragraph_checkpoints")
    calls("bind_committed_graph_delta", "save_ingestion_paragraph_checkpoint")
    calls("bind_committed_graph_delta", "prepare")
    calls("read_committed_graph_prefix", "load_committed_paragraph_receipt_bindings")
    calls("read_committed_graph_prefix", "_replay_committed_graph_bindings")
    review_dispatch = [
        node
        for node in ast.walk(cli)
        if isinstance(node, ast.If)
        and isinstance(node.test, ast.BoolOp)
        and "args.review_command in" in ast.unparse(node.test)
        and "edit-plan" in ast.unparse(node.test)
    ]
    assert len(review_dispatch) == 1
    assert any(
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "_review_patch_command"
        for node in ast.walk(review_dispatch[0])
    ), "Follow every graph review command to the same CLI transport."
    calls("_review_patch_command", "create_review_patch_command_service")
    for method in ("board", "list", "show", "next", "plan", "plan_held", "edit", "commit"):
        calls("_review_patch_command", method)
    cmd_tree = ast.parse((roots[0] / "graph_patch_review_commands.py").read_text())
    (service_class,) = [
        node
        for node in cmd_tree.body
        if isinstance(node, ast.ClassDef) and node.name == "ReviewPatchCommandService"
    ]
    methods = {node.name: node for node in service_class.body if isinstance(node, ast.FunctionDef)}
    for method, callee in (
        ("board", "build_review_patch_board"),
        ("plan", "plan_review_patch"),
        ("plan_held", "prepare_held_review_patch"),
        ("edit", "preview_review_patch_edit"),
        ("commit", "commit_review_patch"),
        ("commit", "commit_held_review_patch"),
    ):
        assert any(
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == callee
            for node in ast.walk(methods[method])
        ), f"Follow {method} transport-independent review command to {callee}."
    # The held selection needs the same owned read session as the board.
    # Do not permit a second board build in a separate show/selection call.
    (owned_workspace,) = [
        node
        for node in methods["workspace"].body
        if isinstance(node, ast.FunctionDef) and node.name == "workspace"
    ]
    workspace_board_calls = [
        node
        for node in ast.walk(methods["workspace"])
        if isinstance(node, ast.Call)
        and (
            isinstance(node.func, ast.Name)
            and node.func.id in {"build_review_patch_board", "read_verified_review_source"}
            or isinstance(node.func, ast.Attribute)
            and node.func.attr == "board"
        )
    ]
    assert len(workspace_board_calls) == 1, "One workspace refresh consumes one verified board."
    assert ast.unparse(workspace_board_calls[0]) == (
        "read_verified_review_source(request.ingestion_run_id, session.ledger, self._archive)"
    )
    assert any(
        isinstance(node, ast.Assign)
        and ast.unparse(node.targets[0]) == "source"
        and node.value is workspace_board_calls[0]
        for node in owned_workspace.body
    )
    assert any(
        isinstance(node, ast.Assign)
        and ast.unparse(node.targets[0]) == "choices"
        and ast.unparse(node.value) == "session.held_choices"
        for node in owned_workspace.body
    ), "Default workspace uses the existing one-choice reader."
    for exact_call in (
        "_queue(source.board)",
        "_selection(source.board, request.patch_id, choices, source)",
        "_held_choice_summary(source, request.patch_id, session.held_choices_batch)",
    ):
        assert any(
            isinstance(node, ast.Call) and ast.unparse(node) == exact_call
            for node in ast.walk(owned_workspace)
        )
    assert any(
        isinstance(node, ast.Call) and ast.unparse(node) == "self._run(False, workspace)"
        for node in ast.walk(methods["workspace"])
    ), "Build and project the same board inside one shared read session."
    calls("prepare_held_review_patch", "VerifiedHeldEventSource")
    held_tree = ast.parse((roots[0] / "graph_patch_review_held.py").read_text())
    (source_class,) = [
        node
        for node in held_tree.body
        if isinstance(node, ast.ClassDef) and node.name == "VerifiedHeldEventSource"
    ]
    held_methods = {
        node.name: node for node in source_class.body if isinstance(node, ast.FunctionDef)
    }
    for method, callees in (
        (
            "project_verified_paragraph",
            (
                "verify_retained_pins",
                "_selected_binding",
                "read_hybrid_paragraph_stage_outputs",
                "paragraph_input_from_validated_receipt",
            ),
        ),
        ("load_paragraph", ("verify_retained_pins", "_load_bound_paragraph")),
        ("_load_bound_paragraph", ("_selected_binding", "load_inspection_paragraph")),
        ("load_grouped_paragraphs", ("verify_retained_pins", "_load_bound_paragraph")),
    ):
        for callee in callees:
            assert any(
                isinstance(node, ast.Call)
                and (
                    node.func.id
                    if isinstance(node.func, ast.Name)
                    else node.func.attr
                    if isinstance(node.func, ast.Attribute)
                    else None
                )
                == callee
                for node in ast.walk(held_methods[method])
            ), f"Follow selected held Event source authority from {method} to {callee}."
    calls("validate_hybrid_paragraph_receipt", "read_hybrid_paragraph_stage_outputs")
    calls("read_hybrid_paragraph_stage_outputs", "read_hybrid_stage_output")
    calls("_load_event_review_evidence", "project_verified_paragraph")
    calls("_load_event_review_evidence", "load_paragraph")
    calls("stage_held_event_construction", "_load_event_review_evidence")
    calls("_event_proposal_scope_validator", "_load_event_review_evidence")
    ui_branches = [
        node
        for node in ast.walk(cli)
        if isinstance(node, ast.If)
        and ast.unparse(node.test) == "args.command == 'review' and args.review_command == 'ui'"
    ]
    assert len(ui_branches) == 1
    for callee in ("serve_review_ui", "create_review_patch_command_service"):
        assert any(
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == callee
            for node in ast.walk(ui_branches[0])
        )
    calls("serve_review_ui", "ReviewUiServer")
    calls("serve_review_ui", "serve_forever")
    http_tree = ast.parse((roots[1] / "review_ui/http.py").read_text())
    (handler,) = [
        node
        for node in http_tree.body
        if isinstance(node, ast.ClassDef) and node.name == "_ReviewUiHandler"
    ]
    (post,) = [
        node
        for node in handler.body
        if isinstance(node, ast.FunctionDef) and node.name == "do_POST"
    ]
    for method in ("workspace", "plan", "plan_held", "edit", "commit"):
        assert any(
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == method
            for node in ast.walk(post)
        ), f"Local review transport delegates {method} to the shared command service."
    calls("create_review_patch_command_service", "sqlite_ledger_transaction")
    assert any(
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "sqlite_ledger_transaction"
        and any(
            keyword.arg == "immediate" and ast.unparse(keyword.value) == "write"
            for keyword in node.keywords
        )
        for node in ast.walk(owner("create_review_patch_command_service"))
    ), "Review write uses the same owning immediate transaction across transports."
    assert any(
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "_run"
        and ast.unparse(node.args[0]) == "True"
        for node in ast.walk(methods["commit"])
    )
    calls("run_review_next_decision", "_require_legacy_blind_reviewable")
    calls("validate_review_drain_selection", "_require_legacy_blind_reviewable")
    calls("plan_review_patch", "prepare_review_patch")
    calls("prepare_review_patch", "read_verified_review_source")
    calls("prepare_review_patch", "_prepare_review_patch_for_board")
    calls("_prepare_review_patch_for_board", "VerifiedAssertionPublication")
    calls("_prepare_review_patch_for_board", "_prepare_selected_review_patch")
    calls("_prepare_selected_review_patch", "prepare_proposed_change_approval")
    calls("_prepare_selected_review_patch", "prepare_proposed_change_edit")
    calls("_prepare_review_patch_for_board", "resolve_review_patch_edits")
    calls("preview_review_patch_edit", "prepare_review_patch")
    calls("edit_proposed_change", "prepare_proposed_change_edit")
    calls("edit_proposed_change", "apply_prepared_proposed_change_acceptance")
    calls("approve_proposed_change", "prepare_proposed_change_approval")
    calls("approve_proposed_change", "apply_prepared_proposed_change_acceptance")
    calls("commit_review_patch", "prepare_review_patch_for_commit")
    calls("prepare_review_patch_for_commit", "read_verified_review_source")
    calls("prepare_review_patch_for_commit", "_prepare_review_patch_for_board")
    calls("prepare_review_patch_for_commit", "_relevant_review_plan_content")
    calls("commit_review_patch", "apply_prepared_proposed_change_acceptance")
    calls("commit_review_patch", "reject_proposed_change")
    calls("commit_review_patch", "save_review_patch_decision_receipt")
    calls("create_review_patch_command_service", "read_held_event_choices")
    calls("create_review_patch_command_service", "stage_held_event_construction")
    calls("prepare_held_review_patch", "read_verified_review_source")
    calls("prepare_held_review_patch", "selected_held_event")
    calls("prepare_held_review_patch", "stage")
    calls("_held_event_choices_from_evidence", "subject_reference_choice_id")
    calls("_held_event_choices_from_evidence", "native_held_literal_packet")
    calls("stage_held_event_construction", "native_held_literal_packet")
    calls("native_held_literal_packet", "native_held_literal_option")
    calls("native_held_literal_option", "bind_complete_predicate_arguments")
    calls("native_held_literal_option", "native_literal_extent_owned")
    calls("native_held_literal_packet", "with_verified_native_literal_roles")
    calls("native_held_literal_packet", "source_range_outside_quotation_scope")
    calls("bind_complete_predicate_arguments", "source_range_outside_quotation_scope")
    calls("source_range_outside_quotation_scope", "_paired_quotation")
    calls("compose_event_from_resolution", "with_verified_native_literal_roles")
    calls("with_verified_native_literal_roles", "validate_exact_argument_interpretation")
    calls("validate_exact_argument_interpretation", "exact_temporal_attachment")
    calls("bind_complete_predicate_arguments", "exact_temporal_attachment")
    calls("with_verified_native_literal_roles", "native_literal_extent_owned")
    calls("with_verified_native_literal_roles", "_source_constituent")
    calls("build_constituent_candidate_inventory", "_source_constituent")
    calls("bind_complete_predicate_arguments", "complete_owned_native_literal")
    calls("complete_owned_native_literal", "_native_literal_owned_tokens")
    calls("native_literal_extent_owned", "_native_literal_owned_tokens")
    calls("stage_held_event_construction", "require_native_review_subject_choice")
    calls("_event_proposal_scope_validator", "native_review_subject_identity")
    calls("_recompose_review_packet", "apply_reviewed_native_literal")
    calls("_attach_reviewed_native_option", "native_held_literal_packet")
    calls("compose_event_from_resolution", "_require_reviewed_native_literal")
    calls("stage_held_event_construction", "_record_review_packet_decision")
    calls("stage_held_event_construction", "_reviewed_source_statement_connection")
    calls("_event_proposal_scope_validator", "_reviewed_source_statement_connection")
    calls("_compose_review_packet", "compose_ingested_event")
    calls("compose_ingested_event", "compose_event_from_resolution")
    calls("_record_review_packet_decision", "record_event_construction_decision")
    calls("record_event_construction_decision", "_record_literal_source_subject_decision")
    calls("record_event_construction_decision", "_persist_bound_construction_review")
    calls("_record_literal_source_subject_decision", "_persist_bound_construction_review")
    calls("bind_complete_predicate_arguments", "_assemble_literal_event")
    calls("_assemble_literal_event", "is_leading_source_review_presentation")
    calls("inspect_fronted_reporting_scope", "is_leading_source_review_presentation")
    calls("_compose_review_packet", "_require_reviewed_subject_choice")
    calls("_require_reviewed_subject_choice", "subject_reference_choice_id")
    calls("stage_held_event_construction", "_recompose_review_packet")
    calls("_held_event_choices_from_evidence", "held_pending_subject_identities")
    calls("held_pending_subject_identities", "_held_source_subject_identities")
    calls("_held_source_subject_identities", "_held_source_identity")
    calls("_held_source_identity", "exact_source_local_mention")
    calls("stage_held_event_construction", "stage_held_pending_subject_identity")
    calls("stage_held_pending_subject_identity", "_stage_pending_source_identity")
    calls("_stage_pending_source_identity", "prepare_proposed_change_approval")
    calls("_stage_pending_source_identity", "apply_prepared_proposed_change_acceptance")
    calls("stage_held_event_construction", "stage_native_literal_participant_operations")
    calls("stage_native_literal_participant_operations", "_stage_held_source_identity_operation")
    calls("stage_held_event_construction", "stage_reporting_origin_operation")
    calls("stage_reporting_origin_operation", "_stage_held_source_identity_operation")
    calls("_stage_held_source_identity_operation", "_stage_pending_source_identity")
    calls("native_held_literal_option", "native_literal_object_participants")
    calls("_accepted_held_identity_provenance", "_require_exact_approved_identity")
    calls("_attach_reviewed_native_option", "require_approved_reporting_origin")
    calls("require_approved_reporting_origin", "_require_exact_approved_identity")
    calls("_require_exact_approved_identity", "reuse_approved_dependency")
    owner("_require_exact_approved_identity")
    calls("bind_complete_predicate_arguments", "fronted_reporting_carrier")
    calls("build_decontextualized_proposition", "fronted_reporting_carrier")
    calls("_project_board", "reuse_approved_dependency")
    calls("_prepare_selected_review_patch", "reuse_approved_dependency")
    calls("bind_review_decision", "review_decision_binding_sha256")
    calls("_event_proposal_scope_validator", "review_decision_binding_sha256")
    calls("_event_proposal_scope_validator", "review_patch_decision_receipt_id")
    calls("stage_held_event_construction", "prepare_proposed_change_approval")
    calls("stage_held_event_construction", "require_pending_record_absence")
    calls("prepare_held_review_patch", "require_pending_record_absence")
    calls("_prepare_selected_review_patch", "require_pending_record_absence")
    calls("prepare_held_review_patch", "reviewed_event_subject_body")
    calls("resolve_review_patch_edits", "reviewed_event_subject_body")
    calls("prepare_held_review_patch", "prepare_proposed_change_edit")
    calls("commit_held_review_patch", "prepare_held_review_patch")
    calls("commit_held_review_patch", "apply_prepared_proposed_change_acceptance")
    calls("commit_held_review_patch", "prepared_proposed_change_result")
    calls("apply_prepared_proposed_change_acceptance", "prepared_proposed_change_result")
    owner("prepared_proposed_change_result")
    calls("commit_held_review_patch", "reject_proposed_change")
    calls("commit_held_review_patch", "save_review_patch_decision_receipt")
    calls("commit_held_review_patch", "_prior_exact_receipt")
    calls("commit_review_patch", "_prior_exact_receipt")
    calls("prepare_proposed_change_approval", "_validate_accepted_record_references")
    calls("prepare_proposed_change_approval", "_prepared_assertion_evidence_links")
    calls("_prepare_selected_review_patch", "QualifiedSourceConnection")
    calls("prepare_proposed_change_approval", "_carry_qualified_source_connection")
    calls("prepare_proposed_change_edit", "_carry_qualified_source_connection")
    calls("_carry_qualified_source_connection", "reviewed_event_subject_body")
    calls("_validate_accepted_record_references", "require_qualified_event_attachment")
    calls("_edges", "require_qualified_event_attachment")
    owner("require_qualified_event_attachment")
    calls("build_review_patch_board", "read_verified_review_source")
    calls("read_verified_review_source", "load_committed_paragraph_receipt_bindings")
    calls("read_verified_review_source", "_replay_committed_graph_bindings")
    calls("read_verified_review_source", "read_document_plan_from_parents")
    calls("validate_assertion_publications", "validate_reconciled_assertion_parents")
    calls("validate_reconciled_assertion_parents", "retained_for")
    calls("validate_reconciled_assertion_parents", "_validate_reconciled_direct_event_assertion")
    calls("read_verified_review_source", "require_committed_document_activity")
    calls("read_verified_review_source", "_project_board")
    calls("_project_board", "_qualified_roots")
    calls("_project_board", "_source_endpoint_selectors")
    calls("_project_board", "review_record_references")
    calls("_replay_committed_graph_bindings", "prepare")
    calls("_replay_committed_graph_bindings", "apply")
    calls("_qualified_subject_edges", "bind_direct_event_subject")
    calls("_qualified_subject_edges", "_project_qualified_event_neighborhood")
    calls("_project_qualified_event_neighborhood", "_project_qualified_addressed_report")
    calls("_project_qualified_event_neighborhood", "_require_native_direct_source")
    calls("_project_qualified_event_neighborhood", "_project_qualified_object_participants")
    calls("_project_qualified_object_participants", "native_literal_object_participants")
    calls("_project_qualified_object_participants", "_qualified_source_participant")
    calls("_project_qualified_addressed_report", "_qualified_source_participant")
    calls("native_literal_object_participants", "complete_predicate_frame")
    calls("_project_board", "AssertionObjectParticipant")
    calls("_edges", "assertion_participants")
    owner("native_literal_object_participants")
    owner("_qualified_source_participant")
    calls("_qualified_source_participant", "exact_source_local_mention")
    owner("exact_source_local_mention")
    calls("load_hybrid_event_semantics_with_trigger", "_specialist_literal_candidate")
    calls("replay_hybrid_proposal_plan", "_load_lineage")
    calls("_load_lineage", "load_hybrid_event_semantics_with_trigger")
    calls("_project_qualified_addressed_report", "native_addressed_report_arguments")
    calls("native_addressed_report_arguments", "complete_predicate_frame")
    calls("bind_complete_predicate_arguments", "complete_predicate_frame")
    calls("bind_complete_predicate_arguments", "exact_nested_subject_name")
    calls("exact_nested_subject_name", "exact_named_occurrence")
    calls("exact_nested_subject_name", "named_descriptor_range")
    calls("_specialist_literal_candidate", "_compatible_native_subject_names")
    calls("_compatible_native_subject_names", "_direct_source_name_admitted")
    calls("_admit_direct_source_candidate", "_direct_source_name_admitted")
    owner("exact_nested_subject_name")
    calls("_project_qualified_authored_quote_neighborhoods", "_absolute_source_range")
    calls("_project_qualified_standing_fact_neighborhoods", "build_standing_fact_assertion")
    calls("run_hybrid_standing_fact_plan", "_qualify_standing_fact_draft")
    calls("validate_hybrid_paragraph_receipt", "qualified_role_identity_enabled")
    local_identity = ast.parse((roots[0] / "local_identity_projection.py").read_text())
    (local_fold,) = [
        n
        for n in local_identity.body
        if isinstance(n, ast.ClassDef) and n.name == "LocalIdentityFold"
    ]
    (preparation,) = [
        n for n in local_fold.body if isinstance(n, ast.FunctionDef) and n.name == "prepare"
    ]
    assert (
        len(
            [
                n
                for n in ast.walk(preparation)
                if isinstance(n, ast.Call)
                and isinstance(n.func, ast.Name)
                and n.func.id == "qualified_role_source_aliases"
            ]
        )
        == 1
    )
    assert len(declarations["qualified_role_source_aliases"]) == 1

    calls("_qualify_standing_fact_draft", "run_bounded_extraction")
    calls("_qualify_standing_fact_draft", "classify")
    calls("_qualify_standing_fact_draft", "build_proposition_decision")
    owner("qualified_standing_fact_members")
    calls("qualified_standing_fact_members", "_standing_fact_proposition_lineage_required")
    calls("_standing_fact_assertion_lineage", "_standing_fact_proposition_lineage_required")
    graph_fold = ast.parse((roots[0] / "committed_graph_delta.py").read_text())
    (graph_identity_prepare,) = [
        method
        for node in graph_fold.body
        if isinstance(node, ast.ClassDef) and node.name == "CommittedGraphFold"
        for method in node.body
        if isinstance(method, ast.FunctionDef) and method.name == "_prepare_identity"
    ]
    (graph_fold_class,) = [
        node
        for node in graph_fold.body
        if isinstance(node, ast.ClassDef) and node.name == "CommittedGraphFold"
    ]
    methods = {
        node.name: node for node in graph_fold_class.body if isinstance(node, ast.FunctionDef)
    }
    for name in ("prepare_late_named_identity", "prepare"):
        assert any(
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "_prepare_identity"
            for node in ast.walk(methods[name])
        )
    assert any(
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "verify_late_named_source_judgments"
        for node in ast.walk(methods["prepare"])
    )
    calls("apply_late_named_identity", "_apply_contextual_named_references")
    owner("_apply_contextual_named_references")
    assert any(
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "qualified_standing_fact_members"
        for node in ast.walk(graph_identity_prepare)
    )
    calls("run_hybrid_mention_preview", "build_context_manifest")
    calls("create_analysis_unit_from_retrieval_selection", "_dependency_nodes_for_focus")
    calls("_dependency_nodes_for_focus", "authored_quote_predecessor")
    calls("_context_candidates", "_quote_only_predecessors")
    calls("_quote_only_predecessors", "authored_quote_predecessor")
    calls("_validate_context_manifest_artifact", "_verify_quote_predecessor_candidates")
    calls("_verify_quote_predecessor_candidates", "_quote_only_predecessors")
    calls("run_hybrid_document_ingestion", "authored_quote_context_for_work")
    calls("_prepare_paragraph_mentions", "_hybrid_stage_transaction")
    calls("_run_paragraph", "_hybrid_stage_transaction")
    calls("run_hybrid_paragraph_composition", "_hybrid_stage_transaction")
    calls("_hybrid_stage_transaction", "sqlite_ledger_transaction")
    calls("validate_hybrid_paragraph_receipt", "authored_quote_context_for_work")
    calls("authored_quote_context_for_work", "build_authored_quote_context_packet")
    calls("build_authored_quote_context_packet", "_reporting_carrier_candidate")
    calls("build_authored_quote_context_packet", "authored_quote_evidence_target")
    calls("run_hybrid_event_semantics_preview", "_authored_quote_evidence")
    calls("load_hybrid_event_semantics_with_trigger", "_authored_quote_evidence")
    calls("authored_quote_evidence_target", "source_span_evidence_target")
    calls("run_hybrid_event_semantics_preview", "_verified_authored_quote_carrier")
    calls("load_hybrid_event_semantics_with_trigger", "_verify_authored_quote_attribution")
    calls("_verify_authored_quote_attribution", "_verify_semantic_support_execution")
    calls("_verify_direct_support_execution", "_verify_semantic_support_execution")
    calls("_authored_quote_assertion_change", "_source_report_assertion_change")
    calls("_direct_event_assertion_change", "_source_report_assertion_change")
    calls("build_reconciled_document_proposal_plan", "_validate_authored_quote_parent_membership")
    calls("_build_segment_evidence", "source_span_evidence_target")
    calls("_project_qualified_event_subject_links", "bind_direct_event_subject")

    local_fold_path = roots[0] / "local_identity_projection.py"
    (fold_owner,) = [
        node
        for node in ast.parse(local_fold_path.read_text()).body
        if isinstance(node, ast.ClassDef) and node.name == "LocalIdentityFold"
    ]
    (prepare_owner,) = [
        node
        for node in fold_owner.body
        if isinstance(node, ast.FunctionDef) and node.name == "prepare"
    ]
    for callee in (
        "entity_mention_evidence",
        "local_provisional_entity_id",
        "_source_occurrence_target",
        "_explicit_alias_redirect",
    ):
        owner(callee)
        assert any(
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == callee
            for node in ast.walk(prepare_owner)
        )
    calls("_source_occurrence_target", "build_identity_occurrence_evidence_target")
    (authority_owner,) = [
        node
        for node in fold_owner.body
        if isinstance(node, ast.FunctionDef) and node.name == "has_exact_actor_authority"
    ]
    assert any(
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "_source_occurrence_target"
        for node in ast.walk(authority_owner)
    )
    # The old model branches may coordinate residual judgments, but must
    # not independently decide the source-only route.
    deterministic_reasons = {
        "gerundive_compound_occurrence",
        "non_gerundive_compound_modifier",
        "support_verb_nominal_head",
        "bare_have_proform_or_state",
    }
    for route in ("_route_noun_candidate", "_route_verb_candidate"):
        assert not deterministic_reasons.intersection(
            node.value
            for node in ast.walk(owner(route))
            if isinstance(node, ast.Constant) and isinstance(node.value, str)
        ), f"{route} must defer source-only decisions to their grepable owner."
