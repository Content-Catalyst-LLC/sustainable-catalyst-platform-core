import logging

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from .config import Settings
from .request_tracing import RequestTraceMiddleware
from .service_registry import GatewaySettings, ServiceRegistry
from .services.gateway import GatewayRuntime
from .services.live_data import LiveDataRuntime
from .database import Database
from .migrations import run_migrations
from .public_api_auth import PublicApiMiddleware
from .routers import (
    developer_admin,
    dossier_center,
    dossier_public_site,
    developer_portal,
    data_fabric,
    entities,
    economic_data,
    evidence,
    evidence_explorer,
    explorer,
    gateway,
    facilities,
    humanitarian,
    country_evidence,
    cross_product_exchange,
    scale,
    governance,
    certification,
    observability,
    operations,
    continuity,
    resilience,
    lifecycle,
    federation,
    capacity,
    credentials,
    workload_governance,
    foundations,
    imports,
    international_law,
    scientific_data,
    scientific_service_fabric,
    scientific_objects,
    research_objects,
    visual_reasoning,
    visual_runtime,
    visual_composition,
    visual_grammar,
    visual_linked_views,
    visual_query_exploration,
    visual_model_construction,
    visual_predictive_intelligence,
    visual_forensics_workbench,
    visual_decision_intelligence,
    unified_visual_reasoning,
    cross_product_visual_runtime_integration,
    unified_research_projects,
    research_lineage,
    research_methodology,
    reproducible_research,
    research_notebooks,
    research_intelligence,
    hypothesis_intelligence,
    research_arguments,
    research_conclusions,
    research_publications,
    peer_review_intelligence,
    cross_study_synthesis,
    research_programs,
    research_portfolios,
    research_protocols,
    computation_lineage,
    unified_inference,
    research_quality_audit,
    research_workflows,
    research_context_handoffs,
    research_project_state,
    research_contributor_provenance,
    research_validation_challenge,
    scholarly_interoperability,
    unified_research_runtime,
    platform_research_certification,
    unified_research_scientific_runtime,
    analytical_runtime_provider,
    analytical_result_provenance,
    statistical_reasoning,
    computational_runtime_objects,
    runtime_adapter_registry,
    execution_environment_provenance,
    computational_job_runtime,
    julia_runtime_integration,
    ai_model_objects,
    ai_training_lineage,
    ai_inference_provenance,
    prompt_context_retrieval,
    ai_evaluation_benchmark,
    ai_experiment_reproducibility,
    ai_error_robustness,
    ai_calibration_drift_risk,
    ai_research_object_system,
    r_runtime_migration,
    statistical_analysis,
    scientific_registry,
    runtime_data_interchange,
    cross_runtime_workflows,
    reproducible_environments,
    verification_reproduction,
    runtime_security,
    unified_runtime,
    runtime_fabric_certification,
    stan_runtime,
    octave_runtime,
    gretl_hansl_runtime,
    haskell_runtime,
    fortran_runtime,
    c_cpp_runtime,
    rust_runtime,
    go_runtime,
    python_runtime,
    prolog_runtime,
    jvm_runtime,
    machine_learning_models,
    ml_training_lineage,
    ml_dataset_provenance,
    ml_evaluation_uncertainty,
    ml_explainability_interpretation,
    ml_embedding_representation,
    ml_inference_prediction_provenance,
    jvm_language_profiles,
    uncertainty_probabilistic_evidence,
    visualization_registry,
    system_maps,
    flow_maps,
    scenario_landscapes,
    model_canvas,
    scenario_compute,
    uncertainty_reasoning,
    uncertainty_compute,
    causal_systems,
    spatial_temporal,
    research_visual_explanations,
    cross_product_visual_research,
    reproducible_visual_knowledge,
    open_forensics,
    predictive_intelligence,
    ledger,
    live_data,
    meta,
    predicates,
    public_api,
    relationships,
    reliability,
    trust_admin,
    trust_center,
    trust_public,
    workflow_public,
    workflows,
    ml_model_registry_packages,
    multilingual_text_language,
    linguistic_annotation,
    translation_alignment,
    historical_language_variant,
    cross_lingual_semantic_exchange,
    graph_machine_learning,
    graph_embedding_runtime,
    graph_classification,
    graph_link_prediction,
    graph_anomaly_detection,
    knowledge_graph_representation_learning,
    evidence_graph_neural_validation,
    entity_resolution_identity_graph,
    temporal_identity_intelligence,
    probabilistic_record_linkage,
    cross_source_entity_reconciliation,
    public_record_documentary_source,
    relationship_discovery_hypotheses,
    network_structure_community_motif,
    explainable_connection_paths_evidence_chains,
    multi_hop_research_investigation_graph_reasoning,
    contradictory_identity_relationship_resolution,
    entity_centric_timeline_event_association,
    reproducible_graph_investigation_package,
    federated_evidence_graph_exchange,
    unified_entity_evidence_intelligence_runtime,
    unified_runtime_policy_capability_negotiation,
    unified_entity_evidence_query_api,
    investigation_session_research_context_runtime,
    cross_product_intelligence_handoff,
    signed_runtime_artifacts_execution_attestations,
    federation_governance_trust_policy_runtime,
    unified_runtime_observability_audit_drift_intelligence,
    entity_evidence_runtime_performance_scale,
    unified_core_production_certification_soak,
    sustainable_catalyst_computational_research_core,
    context_semantic_frame,
    discourse_rhetorical_semantics,
    coreference_referential_identity,
    temporal_spatial_language_grounding,
    epistemic_modal_negation_certainty,
    pragmatic_meaning_speech_act_intent,
    cross_document_context_graph,
    multilingual_context_semantic_alignment,
    contextual_semantic_evaluation,
    unified_semantic_context_runtime,
    contextual_memory_semantic_state,
    context_retrieval_relevance,
    claim_alignment_agreement_contradiction,
    evidence_context_integration,
    contextual_causal_language_mechanism,
    narrative_framing_perspective,
    cross_source_semantic_reconciliation,
    contextual_hypothesis_competing_explanations,
    semantic_synthesis_research_answer,
    unified_contextual_reasoning_runtime,
    external_provider_registry,
    computational_provider_contract,
    connector_execution_profiles,
)
from app.routers.spark_runtime import router as spark_runtime_router


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    logging.basicConfig(level=getattr(logging, settings.log_level, logging.INFO))

    app = FastAPI(
        title=settings.app_name,
        version=settings.version,
        description=(
            "Universal Entity Registry, governed Knowledge Graph, Evidence Ledger, "
            "source snapshots, calculation traces, provenance records, review "
            "workflows, tamper-evident audit infrastructure, a unified public API, "
            "developer applications, scoped credentials, usage controls, webhooks, "
            "SDK assets, a public Trust Center, evaluation runs, incidents, "
            "limitations, attestations, signature dossiers, end-to-end workflows, a unified service gateway, and a governed free live-data connector gateway, an international-law and United Nations record layer, a scientific data connector and discovery layer, an economics and official-statistics record layer, a geospatial, time-series, STAC, map-layer, and scientific-asset fabric, a streaming, alerts, connector-worker, replay, stale-source, and provider-failover reliability plane, and a provenance-preserving operational facility and status-observation registry, and a humanitarian access and essential-services evidence fabric, plus a country evidence federation and reconciliation plane, and an Earth, Ocean, Space, and Scientific Service Fabric, plus a governed Cross-Product Evidence Exchange for Sustainable Catalyst, and a distributed processing, storage, backpressure, retention, and scale-control plane, plus a governance, access-decision, retention-policy, and tamper-evident audit control plane, and a production certification, migration-assurance, and recovery-readiness control plane, plus a first-party observability, service-level-objective, and production-operations control plane, and an incident-response, change-control, and operator-confirmed rollback-coordination plane, plus continuity, backup-verification, restore-rehearsal, and disaster-recovery objective controls, and multi-region resilience, replication-aware failover assessment, degraded-mode routing, and operator-coordinated recovery controls, plus governed data lifecycle, archival integrity, preservation manifests, policy/legal holds, tombstone lineage, and non-destructive restoration controls, and a Federated Core trusted-node exchange with authenticated reference-first manifests and conflict-safe remote-reference intake, plus capacity forecasting and resource governance with bounded forecasts, budgets, advisory soft limits, public-safe status, and non-actuating certification controls, and secret-free identity, credential, cryptographic-key version, rotation, revocation, and credential-use lifecycle governance, plus database-shared distributed quotas, workload classes, priority and fairness controls, SLO/capacity-aware admission, and auditable hard workload protection, plus governed scientific object storage, credential-free external references, derived-object lineage, and a provider-neutral processing adapter fabric, and a graph-native research object and model foundation spanning projects, models, immutable versions, variables, parameters, scenarios, model runs, and results, plus a governed scenario compute orchestration plane for reproducible external Lab/Workbench execution handoffs, bounded uncertainty compute runtime integration for deterministic sampling, sensitivity post-processing, ensemble statistics, empirical probability estimation, and governed runtime handoffs, and a renderer-neutral visual reasoning object model for semantic visual objects, elements, relations, layers, annotations, source bindings, and reproducible snapshots, and a governed visualization specification and renderer-contract registry with compatibility resolution and non-executing renderer selection records, plus governed System Maps with explicit boundaries, domains, memberships, saved views, structural validation, and renderer-neutral specification compilation, and governed Flow Maps with typed channels, relation-bound directed flows, quantitative metadata, node-state observations, unit-safe balance summaries, validation, and renderer-neutral specification compilation, plus governed cross-product visual research objects that preserve product identity, references, provenance, semantic relations, portable packages, and renderer-neutral composition contracts across Sustainable Catalyst runtimes, and a Reproducible Visual Knowledge Layer for locked input manifests, environment capture, external replay plans, integrity fingerprints, verification records, immutable snapshots, and portable reproducibility packages, plus Open Forensics with governed investigations, typed forensic objects, evidence/source provenance, semantic relations, immutable forensic snapshots, tamper-evident custody event chains, evidence seals, integrity checks, continuity assessments, and externally attestable custody records, plus structured claims, explicit contradictions, competing hypotheses, evidence-position assessments, descriptive hypothesis matrices, and immutable reasoning snapshots without automated contradiction detection, truth determination, hypothesis ranking, probability assignment, verdict generation, or legal-conclusion inference, plus forensic timeline and event reconstruction with evidence-linked events, bounded temporal assertions, explicit event relations, reconstruction hypotheses, saved timeline views, renderer-neutral timeline specifications, and immutable timeline snapshots without automated event inference or sequence-truth determination, plus forensic spatial/temporal evidence integration with governed places, evidence/location and event/place bindings, spatial uncertainty envelopes, trajectory evidence, explicit space-time intersections, linked map-timeline scene specifications, and reference-first Site Intelligence handoffs without Core-side reprojection, routing, spatial joins, or remote sensing, plus testimony, statements, and documentary evidence with source-context preservation, speaker/author references, claim bindings, explicit corroboration/contradiction relations, temporal-consistency records, and immutable snapshots without automated identity, authorship, credibility, or truth determination, plus a Forensic Research Graph that unifies explicit references across evidence, objects, custody, claims, hypotheses, events, places, media, quantitative reconstructions, documentary sources, and cross-product handoffs without automated identity, causal, proof, or truth inference, plus Reproducible Investigation Packages that freeze cross-forensics component manifests, environment and artifact references, integrity verifications, review records, and portable snapshots without treating reproducibility as authenticity, admissibility, causation, proof, or truth, plus Predictive Intelligence with governed model identity, target and feature provenance, training-window manifests, forecast runs and observations, time-series dataset and forecast-window registries, rolling/expanding backtest plans, baseline references, leakage-aware folds, prediction-actual records, descriptive evaluation evidence, specialist-runtime handoffs, immutable forecast snapshots, and reproducible backtest packages without Core-side model fitting, forecast/backtest execution, metric computation, ranking, calibration, or truth promotion."
        ),
        contact={
            "name": "Sustainable Catalyst",
            "url": "https://sustainablecatalyst.com/",
        },
        license_info={"name": "MIT"},
    )

    database = Database(settings.database_url)
    run_migrations(database)
    app.state.database = database
    app.state.settings = settings
    gateway_settings = GatewaySettings.from_env()
    app.state.gateway_settings = gateway_settings
    app.state.service_registry = ServiceRegistry.from_env()
    app.state.gateway_runtime = GatewayRuntime(
        app.state.service_registry,
        gateway_settings,
        core_version=settings.version,
    )
    app.state.live_data_runtime = LiveDataRuntime(settings)

    app.add_middleware(PublicApiMiddleware)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(settings.cors_origins),
        allow_credentials=False,
        allow_methods=["GET", "POST", "PATCH", "OPTIONS"],
        allow_headers=[
            "Content-Type",
            "Authorization",
            "X-SC-API-Key",
            "X-SC-Public-Key",
            "X-Request-ID",
            "Last-Event-ID",
            "X-SC-Principal",
            "X-SC-Principal-Type",
            "X-SC-Product",
        ],
        expose_headers=[
            "X-Request-ID",
            "Last-Event-ID",
            "X-SC-Principal",
            "X-SC-Principal-Type",
            "X-SC-Product",
            "X-SC-API-Version",
            "X-RateLimit-Limit-Minute",
            "X-RateLimit-Remaining-Minute",
            "X-RateLimit-Limit-Day",
            "X-RateLimit-Remaining-Day",
            "Retry-After",
            "X-SC-Core-Version",
            "X-SC-Gateway-Service",
            "X-SC-Upstream-Latency-Ms",
            "Server-Timing",
        ],
    )

    app.add_middleware(RequestTraceMiddleware)

    app.include_router(meta.router)
    app.include_router(dossier_center.router)
    app.include_router(dossier_public_site.router)
    app.include_router(trust_center.router)
    app.include_router(developer_portal.router)
    app.include_router(explorer.router)
    app.include_router(evidence_explorer.router)
    app.include_router(predicates.router)
    app.include_router(public_api.router)
    app.include_router(gateway.router)
    app.include_router(live_data.router)
    app.include_router(live_data.public_router)
    app.include_router(reliability.router)
    app.include_router(reliability.public_router)
    app.include_router(facilities.router)
    app.include_router(facilities.public_router)
    app.include_router(humanitarian.router)
    app.include_router(humanitarian.public_router)
    app.include_router(country_evidence.router)
    app.include_router(country_evidence.public_router)
    app.include_router(cross_product_exchange.router)
    app.include_router(cross_product_exchange.public_router)
    app.include_router(scale.router)
    app.include_router(scale.public_router)
    app.include_router(governance.router)
    app.include_router(governance.public_router)
    app.include_router(certification.router)
    app.include_router(certification.public_router)
    app.include_router(observability.router)
    app.include_router(observability.public_router)
    app.include_router(operations.router)
    app.include_router(operations.public_router)
    app.include_router(continuity.router)
    app.include_router(continuity.public_router)
    app.include_router(resilience.router)
    app.include_router(resilience.public_router)
    app.include_router(lifecycle.router)
    app.include_router(lifecycle.public_router)
    app.include_router(federation.router)
    app.include_router(federation.public_router)
    app.include_router(capacity.router)
    app.include_router(capacity.public_router)
    app.include_router(credentials.router)
    app.include_router(credentials.public_router)
    app.include_router(workload_governance.router)
    app.include_router(workload_governance.public_router)
    app.include_router(international_law.router)
    app.include_router(international_law.public_router)
    app.include_router(scientific_data.router)
    app.include_router(scientific_data.public_router)
    app.include_router(scientific_service_fabric.router)
    app.include_router(scientific_service_fabric.public_router)
    app.include_router(scientific_objects.router)
    app.include_router(scientific_objects.public_router)
    app.include_router(research_objects.router)
    app.include_router(research_objects.public_router)
    app.include_router(visual_reasoning.router)
    app.include_router(visual_reasoning.public_router)
    app.include_router(visualization_registry.router)
    app.include_router(visualization_registry.public_router)
    app.include_router(system_maps.router)
    app.include_router(system_maps.public_router)
    app.include_router(flow_maps.router)
    app.include_router(flow_maps.public_router)
    app.include_router(scenario_landscapes.router)
    app.include_router(scenario_landscapes.public_router)
    app.include_router(model_canvas.router)
    app.include_router(model_canvas.public_router)
    app.include_router(scenario_compute.router)
    app.include_router(scenario_compute.public_router)
    app.include_router(uncertainty_reasoning.router)
    app.include_router(uncertainty_reasoning.public_router)
    app.include_router(uncertainty_compute.router)
    app.include_router(uncertainty_compute.public_router)
    app.include_router(causal_systems.router)
    app.include_router(causal_systems.public_router)
    app.include_router(spatial_temporal.router)
    app.include_router(spatial_temporal.public_router)
    app.include_router(research_visual_explanations.router)
    app.include_router(research_visual_explanations.public_router)
    app.include_router(cross_product_visual_research.router)
    app.include_router(cross_product_visual_research.public_router)
    app.include_router(reproducible_visual_knowledge.router)
    app.include_router(reproducible_visual_knowledge.public_router)
    # v2.61.0 renderer-neutral Visual Reasoning Runtime & Scene Graph.
    app.include_router(visual_runtime.router)
    app.include_router(visual_runtime.public_router)
    # v2.62.0 governed interactive renderer and coordinated view composition.
    app.include_router(visual_composition.router)
    # v2.63.0 renderer-neutral Analytical Visualization Grammar.
    app.include_router(visual_grammar.router)
    app.include_router(visual_grammar.public_router)
    # v2.64.0 governed linked views and cross-filter interaction contracts.
    app.include_router(visual_linked_views.router)
    app.include_router(visual_linked_views.public_router)
    # v2.65.0 governed visual query and exploration contracts.
    app.include_router(visual_query_exploration.router)
    app.include_router(visual_query_exploration.public_router)
    # v2.66.0 governed visual model construction and external execution handoffs.
    app.include_router(visual_model_construction.router)
    app.include_router(visual_model_construction.public_router)
    # v2.67.0 governed Visual Predictive Intelligence bindings and overlays.
    app.include_router(visual_predictive_intelligence.router)
    app.include_router(visual_predictive_intelligence.public_router)
    # v2.68.0 governed Visual Forensics Workbench bindings.
    app.include_router(visual_forensics_workbench.router)
    app.include_router(visual_forensics_workbench.public_router)
    # v2.69.0 governed Visual Decision Intelligence workspaces.
    app.include_router(visual_decision_intelligence.router)
    app.include_router(visual_decision_intelligence.public_router)
    # v2.70.0 convergence layer for the Unified Visual Reasoning Engine.
    app.include_router(unified_visual_reasoning.router)
    app.include_router(unified_visual_reasoning.public_router)
    # v2.71.0 shared visual-runtime contracts for specialist Catalyst products.
    app.include_router(cross_product_visual_runtime_integration.router)
    app.include_router(cross_product_visual_runtime_integration.public_router)
    # v2.72.0 first-class Unified Research Project Object Model.
    app.include_router(unified_research_projects.router)
    app.include_router(unified_research_projects.public_router)
    # v2.73.0 Research Lineage & Provenance Graph.
    app.include_router(research_lineage.router)
    app.include_router(research_lineage.public_router)

    app.include_router(research_methodology.router)
    app.include_router(research_methodology.public_router)
    # v2.75.0 portable, immutable Reproducible Research Package Runtime.
    app.include_router(reproducible_research.router)
    app.include_router(reproducible_research.public_router)
    # v2.76.0 Research Notebook & Analytical Narrative.
    app.include_router(research_notebooks.router)
    app.include_router(research_notebooks.public_router)
    # v2.77.0 Finding, Claim & Evidence Intelligence.
    app.include_router(research_intelligence.router)
    app.include_router(research_intelligence.public_router)
    # v2.78.0 Hypothesis & Competing Explanation Engine.
    app.include_router(hypothesis_intelligence.router)
    app.include_router(hypothesis_intelligence.public_router)
    # v2.79.0 Research Argument & Evidentiary Synthesis Engine.
    app.include_router(research_arguments.router)
    app.include_router(research_arguments.public_router)
    # v2.80.0 Research Decision Trace & Conclusion Governance.
    app.include_router(research_conclusions.router)
    app.include_router(research_conclusions.public_router)
    # v2.81.0 Reproducible Research Publication & Scholarly Output Engine.
    app.include_router(research_publications.router)
    app.include_router(research_publications.public_router)
    # v2.82.0 Peer Review, Replication & Rebuttal Intelligence.
    app.include_router(peer_review_intelligence.router)
    app.include_router(peer_review_intelligence.public_router)
    # v2.83.0 Cross-Study Evidence Synthesis & Meta-Research.
    app.include_router(cross_study_synthesis.router)
    app.include_router(cross_study_synthesis.public_router)
    # v2.84.0 Research Program & Longitudinal Knowledge Graph.
    app.include_router(research_programs.router)
    app.include_router(research_programs.public_router)
    # v2.85.0 Research Portfolio & Institutional Knowledge Governance.
    app.include_router(research_portfolios.router)
    app.include_router(research_portfolios.public_router)
    # v2.86.0 Scientific Study & Investigation Protocol Model.
    app.include_router(research_protocols.router)
    app.include_router(research_protocols.public_router)
    # v2.87.0 Computation, Analysis & Execution Lineage.
    app.include_router(computation_lineage.router)
    app.include_router(computation_lineage.public_router)
    # v2.88.0 Unified Findings, Claims & Inference Engine.
    app.include_router(unified_inference.router)
    app.include_router(unified_inference.public_router)
    # v2.89.0 Research Quality, Bias & Methodological Audit Engine.
    app.include_router(research_quality_audit.router)
    app.include_router(research_quality_audit.public_router)
    # v2.90.0 governed research lifecycle coordination and cross-product orchestration.
    app.include_router(research_workflows.router)
    app.include_router(research_workflows.public_router)
    # v2.91.0 Cross-Product Research Context & Handoff Protocol.
    app.include_router(research_context_handoffs.router)
    app.include_router(research_context_handoffs.public_router)
    # v2.92.0 Research Project State, Versioning & Reproducibility.
    app.include_router(research_project_state.router)
    app.include_router(research_project_state.public_router)
    # v2.93.0 Research Roles, Agents & Contributor Provenance Framework.
    app.include_router(research_contributor_provenance.router)
    app.include_router(research_contributor_provenance.public_router)
    # v2.94.0 Research Validation & Challenge Engine.
    app.include_router(research_validation_challenge.router)
    app.include_router(research_validation_challenge.public_router)
    app.include_router(scholarly_interoperability.router)
    app.include_router(scholarly_interoperability.public_router)
    # v2.96.0 Unified Research Runtime Contract.
    app.include_router(unified_research_runtime.router)
    app.include_router(unified_research_runtime.public_router)
    # v2.97.0 Platform Research Integration Certification.
    app.include_router(platform_research_certification.router)
    app.include_router(platform_research_certification.public_router)
    # v3.0.0 unified research, scientific-computing, and investigation milestone runtime.
    app.include_router(unified_research_scientific_runtime.router)
    app.include_router(unified_research_scientific_runtime.public_router)
    # v3.1.0 runtime-neutral Analytical Runtime Provider Contract.
    app.include_router(analytical_runtime_provider.router)
    app.include_router(analytical_runtime_provider.public_router)
    # v3.2.0 Analytical Result & Provenance Integration.
    app.include_router(analytical_result_provenance.router)
    app.include_router(analytical_result_provenance.public_router)
    # v3.3.0 Statistical Reasoning Object Model.
    app.include_router(statistical_reasoning.router)
    app.include_router(statistical_reasoning.public_router)
    # v3.22.0 language-neutral Computational Runtime Object Model.
    app.include_router(computational_runtime_objects.router)
    app.include_router(computational_runtime_objects.public_router)
    # v3.23.0 Runtime Adapter Contract & Capability Registry.
    app.include_router(runtime_adapter_registry.router)
    app.include_router(runtime_adapter_registry.public_router)
    # v3.24.0 Execution Environment & Dependency Provenance.
    app.include_router(execution_environment_provenance.router)
    app.include_router(execution_environment_provenance.public_router)
    # v3.25.0 Unified Computational Job Runtime.
    app.include_router(computational_job_runtime.router)
    app.include_router(computational_job_runtime.public_router)
    app.include_router(julia_runtime_integration.router)
    app.include_router(julia_runtime_integration.public_router)
    # v3.27.0 AI Model & Model-Version Object Model.
    app.include_router(ai_model_objects.router)
    app.include_router(ai_model_objects.public_router)
    # v3.28.0 Dataset, Feature Set & Training Lineage.
    app.include_router(ai_training_lineage.router)
    app.include_router(ai_training_lineage.public_router)
    # v3.29.0 Inference Run & AI Artifact Provenance.
    app.include_router(ai_inference_provenance.router)
    app.include_router(ai_inference_provenance.public_router)
    # v3.30.0 Prompt, Context & Retrieval Object Model.
    app.include_router(prompt_context_retrieval.router)
    app.include_router(prompt_context_retrieval.public_router)
    # v3.31.0 AI Evaluation & Benchmark Object System.
    app.include_router(ai_evaluation_benchmark.router)
    app.include_router(ai_evaluation_benchmark.public_router)
    # v3.32.0 AI Experiment & Reproducibility Packages.
    app.include_router(ai_experiment_reproducibility.router)
    app.include_router(ai_experiment_reproducibility.public_router)
    # v3.33.0 AI Error Analysis, Robustness & Failure Taxonomy.
    app.include_router(ai_error_robustness.router)
    app.include_router(ai_error_robustness.public_router)
    # v3.34.0 AI Calibration, Drift & Risk Monitoring.
    app.include_router(ai_calibration_drift_risk.router)
    app.include_router(ai_calibration_drift_risk.public_router)
    # v3.35.0 Unified AI Research Object System.
    app.include_router(ai_research_object_system.router)
    app.include_router(ai_research_object_system.public_router)
    # v3.36.0 Analytics R Migration / R Runtime 1.0.
    app.include_router(r_runtime_migration.router)
    app.include_router(r_runtime_migration.public_router)
    # v3.37.0 Statistical Analysis Object Model.
    app.include_router(statistical_analysis.router)
    app.include_router(statistical_analysis.public_router)
    # v3.38.0 Scientific Result & Artifact Registry.
    app.include_router(scientific_registry.router)
    app.include_router(scientific_registry.public_router)
    # v3.39.0 Runtime Data Interchange.
    app.include_router(runtime_data_interchange.router)
    app.include_router(runtime_data_interchange.public_router)
    # v3.40.0 Cross-Runtime Research Workflow.
    app.include_router(cross_runtime_workflows.router)
    app.include_router(cross_runtime_workflows.public_router)
    # v3.41.0 Reproducible Environment Packages.
    app.include_router(reproducible_environments.router)
    app.include_router(reproducible_environments.public_router)
    # v3.42.0 Verification & Reproduction Engine.
    app.include_router(verification_reproduction.router)
    app.include_router(verification_reproduction.public_router)
    # v3.43.0 Runtime Security, Isolation & Governance.
    app.include_router(runtime_security.router)
    app.include_router(runtime_security.public_router)
    # v3.44.0 Unified Runtime API & Product Integration.
    app.include_router(unified_runtime.router)
    app.include_router(unified_runtime.public_router)
    # v3.45.0 Runtime Fabric Production Certification.
    app.include_router(runtime_fabric_certification.router)
    app.include_router(runtime_fabric_certification.public_router)
    # v3.46.0 Stan Runtime.
    app.include_router(stan_runtime.router)
    app.include_router(stan_runtime.public_router)
    # v3.47.0 Octave Runtime.
    app.include_router(octave_runtime.router)
    app.include_router(octave_runtime.public_router)
    # v3.48.0 gretl/hansl Runtime.
    app.include_router(gretl_hansl_runtime.router)
    app.include_router(gretl_hansl_runtime.public_router)
    # v3.49.0 Haskell Runtime.
    app.include_router(haskell_runtime.router)
    app.include_router(haskell_runtime.public_router)
    # v3.50.0 Fortran Runtime.
    app.include_router(fortran_runtime.router)
    app.include_router(fortran_runtime.public_router)
    # v3.51.0 C/C++ Runtime.
    app.include_router(c_cpp_runtime.router)
    app.include_router(c_cpp_runtime.public_router)
    # v3.52.0 Rust Runtime.
    app.include_router(rust_runtime.router)
    app.include_router(rust_runtime.public_router)
    # v3.53.0 Go Runtime.
    app.include_router(go_runtime.router)
    app.include_router(go_runtime.public_router)
    # v3.54.0 Python Runtime Core Integration.
    app.include_router(python_runtime.router)
    app.include_router(python_runtime.public_router)
    # v3.55.0 Prolog Logic & Constraint Runtime.
    app.include_router(prolog_runtime.router)
    app.include_router(prolog_runtime.public_router)
    # v3.56.0 JVM Runtime.
    app.include_router(jvm_runtime.router)
    app.include_router(jvm_runtime.public_router)

    # Platform Core v3.57.0 — Machine Learning & Neural Model Object Foundation
    app.include_router(machine_learning_models.router)
    app.include_router(machine_learning_models.public_router)

    # Platform Core v3.58.0 — Training Run, Checkpoint & Experiment Lineage
    app.include_router(ml_training_lineage.router)
    app.include_router(ml_training_lineage.public_router)

    # Platform Core v3.59.0 — Neural Dataset, Feature & Transformation Provenance
    app.include_router(ml_dataset_provenance.router)
    app.include_router(ml_dataset_provenance.public_router)

    # Platform Core v3.60.0 — Neural Evaluation, Calibration & Uncertainty Objects
    app.include_router(ml_evaluation_uncertainty.router)
    app.include_router(ml_evaluation_uncertainty.public_router)

    # Platform Core v3.61.0 — Explainability & Model Interpretation Objects
    app.include_router(ml_explainability_interpretation.router)
    app.include_router(ml_explainability_interpretation.public_router)

    # Platform Core v3.62.0 — Neural Embedding & Representation Intelligence
    app.include_router(ml_embedding_representation.router)
    app.include_router(ml_embedding_representation.public_router)

    # Platform Core v3.63.0 — Neural Inference & Prediction Provenance
    app.include_router(ml_inference_prediction_provenance.router)
    app.include_router(ml_inference_prediction_provenance.public_router)
    # v3.56.1 JVM Language Profiles.
    app.include_router(jvm_language_profiles.router)
    app.include_router(jvm_language_profiles.public_router)
    app.include_router(uncertainty_probabilistic_evidence.router)
    app.include_router(uncertainty_probabilistic_evidence.public_router)
    # Open Forensics includes v2.51.0 Reproducible Investigation Packages.
    app.include_router(open_forensics.router)
    app.include_router(open_forensics.public_router)
    # Predictive Intelligence v2.59.0 adds governed predictive decision intelligence above the v2.58.0 causal-predictive layer.
    app.include_router(predictive_intelligence.router)
    app.include_router(predictive_intelligence.public_router)
    app.include_router(economic_data.router)
    app.include_router(economic_data.public_router)
    app.include_router(data_fabric.router)
    app.include_router(data_fabric.public_router)
    app.include_router(data_fabric.stac_router)
    app.include_router(data_fabric.public_stac_router)
    app.include_router(trust_public.router)
    app.include_router(workflow_public.router)
    app.include_router(entities.router)
    app.include_router(relationships.router)
    app.include_router(evidence.router)
    app.include_router(ledger.router)
    app.include_router(foundations.router)
    app.include_router(imports.router)
    app.include_router(developer_admin.router)
    app.include_router(trust_admin.router)
    app.include_router(workflows.router)

    from .routers import investigation_workspace as _sc320_investigation_workspace
    app.include_router(_sc320_investigation_workspace.router)
    app.include_router(spark_runtime_router)


    # Platform Core v3.64.0 — Neural Model Registry & Reproducible Model Packages
    app.include_router(ml_model_registry_packages.router)
    app.include_router(ml_model_registry_packages.public_router)

    # Platform Core v3.65.0 — Multilingual Text & Language Object Model
    app.include_router(multilingual_text_language.router)
    app.include_router(multilingual_text_language.public_router)

    # Platform Core v3.66.0 — Linguistic Annotation, Token, Morphology & Syntax Provenance
    app.include_router(linguistic_annotation.router)
    app.include_router(linguistic_annotation.public_router)

    # Platform Core v3.67.0 — Translation, Transliteration & Parallel-Text Alignment Objects
    app.include_router(translation_alignment.router)
    app.include_router(translation_alignment.public_router)

    # Platform Core v3.68.0 — Historical Language, Script, Orthography & Variant Identity
    app.include_router(historical_language_variant.router)
    app.include_router(historical_language_variant.public_router)

    # Platform Core v3.69.0 — Cross-Lingual Semantic & Linguistic Exchange Layer
    app.include_router(cross_lingual_semantic_exchange.router)
    app.include_router(cross_lingual_semantic_exchange.public_router)

    # Platform Core v3.70.0 — Graph Machine Learning Foundation
    app.include_router(graph_machine_learning.router)
    app.include_router(graph_machine_learning.public_router)

    # Platform Core v3.71.0 — Graph Embedding Objects & Runtime Contracts
    app.include_router(graph_embedding_runtime.router)
    app.include_router(graph_embedding_runtime.public_router)

    # Platform Core v3.72.0 — Node & Edge Classification Objects
    app.include_router(graph_classification.router)
    app.include_router(graph_classification.public_router)

    # Platform Core v3.73.0 — Link Prediction & Candidate Relationship Objects
    app.include_router(graph_link_prediction.router)
    app.include_router(graph_link_prediction.public_router)

    # Platform Core v3.74.0 — Graph Anomaly Detection
    app.include_router(graph_anomaly_detection.router)
    app.include_router(graph_anomaly_detection.public_router)

    # Platform Core v3.75.0 — Knowledge Graph Representation Learning
    app.include_router(knowledge_graph_representation_learning.router)
    app.include_router(knowledge_graph_representation_learning.public_router)

    # Platform Core v3.76.0 — Evidence Graph Neural Analysis & Validation Workflow
    app.include_router(evidence_graph_neural_validation.router)
    app.include_router(evidence_graph_neural_validation.public_router)

    # Platform Core v3.77.0 — Entity Resolution & Identity Graph Foundation
    app.include_router(entity_resolution_identity_graph.router)
    app.include_router(entity_resolution_identity_graph.public_router)

    # Platform Core v3.78.0 — Temporal Identity, Alias & Name Variant Intelligence
    app.include_router(temporal_identity_intelligence.router)
    app.include_router(temporal_identity_intelligence.public_router)
    app.include_router(probabilistic_record_linkage.router)
    app.include_router(probabilistic_record_linkage.public_router)

    # Platform Core v3.80.0 — Cross-Source Entity Reconciliation & Identity Provenance
    app.include_router(cross_source_entity_reconciliation.router)
    app.include_router(cross_source_entity_reconciliation.public_router)

    # Platform Core v3.81.0 — Public Record & Documentary Source Object Model
    app.include_router(public_record_documentary_source.router)
    app.include_router(public_record_documentary_source.public_router)

    # Platform Core v3.82.0 — Relationship Discovery & Connection Hypothesis Objects
    app.include_router(relationship_discovery_hypotheses.router)
    app.include_router(relationship_discovery_hypotheses.public_router)
    app.include_router(network_structure_community_motif.router)
    app.include_router(network_structure_community_motif.public_router)

    # Platform Core v3.84.0 — Explainable Connection Paths & Evidence Chains
    app.include_router(explainable_connection_paths_evidence_chains.router)
    app.include_router(explainable_connection_paths_evidence_chains.public_router)

    # Platform Core v3.85.0 — Multi-Hop Research & Investigation Graph Reasoning
    app.include_router(multi_hop_research_investigation_graph_reasoning.router)
    app.include_router(multi_hop_research_investigation_graph_reasoning.public_router)
    app.include_router(contradictory_identity_relationship_resolution.router)
    app.include_router(contradictory_identity_relationship_resolution.public_router)
    app.include_router(entity_centric_timeline_event_association.router)
    app.include_router(entity_centric_timeline_event_association.public_router)
    app.include_router(reproducible_graph_investigation_package.router)
    app.include_router(reproducible_graph_investigation_package.public_router)

    # Platform Core v3.89.0 — Federated Evidence Graph Exchange Contract
    app.include_router(federated_evidence_graph_exchange.router)
    app.include_router(federated_evidence_graph_exchange.public_router)

    # Platform Core v3.90.0 — Unified Entity & Evidence Intelligence Runtime
    app.include_router(unified_entity_evidence_intelligence_runtime.router)
    app.include_router(unified_entity_evidence_intelligence_runtime.public_router)

    # Platform Core v3.91.0 — Unified Runtime Policy & Capability Negotiation
    app.include_router(unified_runtime_policy_capability_negotiation.router)
    app.include_router(unified_runtime_policy_capability_negotiation.public_router)

    # Platform Core v3.92.0 — Unified Entity & Evidence Query API
    app.include_router(unified_entity_evidence_query_api.router)
    app.include_router(unified_entity_evidence_query_api.public_router)

    # Platform Core v3.93.0 — Investigation Session & Research Context Runtime
    app.include_router(investigation_session_research_context_runtime.router)
    app.include_router(investigation_session_research_context_runtime.public_router)

    # Platform Core v3.94.0 — Cross-Product Intelligence Handoff Contract
    app.include_router(cross_product_intelligence_handoff.router)
    app.include_router(cross_product_intelligence_handoff.public_router)

    # Platform Core v3.95.0 — Signed Runtime Artifacts & Execution Attestations
    app.include_router(signed_runtime_artifacts_execution_attestations.router)
    app.include_router(signed_runtime_artifacts_execution_attestations.public_router)

    # Platform Core v3.96.0 — Federation Governance, Trust & Policy Runtime
    app.include_router(federation_governance_trust_policy_runtime.router)
    app.include_router(federation_governance_trust_policy_runtime.public_router)
    app.include_router(unified_runtime_observability_audit_drift_intelligence.router)
    app.include_router(unified_runtime_observability_audit_drift_intelligence.public_router)

    # Platform Core v3.98.0 — Entity & Evidence Runtime Performance and Scale
    app.include_router(entity_evidence_runtime_performance_scale.router)
    app.include_router(entity_evidence_runtime_performance_scale.public_router)

    # Platform Core v3.99.0 — Unified Core Production Certification & Soak
    app.include_router(unified_core_production_certification_soak.router)
    app.include_router(unified_core_production_certification_soak.public_router)

    # Platform Core v4.0.0 — Sustainable Catalyst Computational Research Core
    app.include_router(sustainable_catalyst_computational_research_core.router)
    app.include_router(sustainable_catalyst_computational_research_core.public_router)

    # Platform Core v4.1.0 — Context Object & Semantic Frame Foundation
    app.include_router(context_semantic_frame.router)
    app.include_router(context_semantic_frame.public_router)

    # Platform Core v4.2.0 — Discourse Structure & Rhetorical Semantics
    app.include_router(discourse_rhetorical_semantics.router)
    app.include_router(discourse_rhetorical_semantics.public_router)

    # Platform Core v4.3.0 — Coreference, Reference & Referential Identity Intelligence
    app.include_router(coreference_referential_identity.router)
    app.include_router(coreference_referential_identity.public_router)

    # Platform Core v4.4.0 — Temporal & Spatial Language Grounding
    app.include_router(temporal_spatial_language_grounding.router)
    app.include_router(temporal_spatial_language_grounding.public_router)

    # Platform Core v4.5.0 — Epistemic, Modal, Negation & Certainty Semantics
    app.include_router(epistemic_modal_negation_certainty.router)
    app.include_router(epistemic_modal_negation_certainty.public_router)

    # Platform Core v4.6.0 — Pragmatic Meaning, Speech Act & Communicative Intent
    app.include_router(pragmatic_meaning_speech_act_intent.router)
    app.include_router(pragmatic_meaning_speech_act_intent.public_router)

    # Platform Core v4.7.0 — Cross-Document Context Graph
    app.include_router(cross_document_context_graph.router)
    app.include_router(cross_document_context_graph.public_router)

    # Platform Core v4.8.0 — Multilingual Context & Semantic Alignment
    app.include_router(multilingual_context_semantic_alignment.router)
    app.include_router(multilingual_context_semantic_alignment.public_router)

    # Platform Core v4.9.0 — Contextual Semantic Evaluation & Benchmark Framework
    app.include_router(contextual_semantic_evaluation.router)
    app.include_router(contextual_semantic_evaluation.public_router)

    # Platform Core v4.10.0 — Unified Semantic & Contextual Intelligence Runtime
    app.include_router(unified_semantic_context_runtime.router)
    app.include_router(unified_semantic_context_runtime.public_router)

    # Platform Core v4.11.0 — Contextual Memory & Semantic State Foundation
    app.include_router(contextual_memory_semantic_state.router)
    app.include_router(contextual_memory_semantic_state.public_router)

    # Platform Core v4.12.0 — Context Retrieval & Relevance Intelligence
    app.include_router(context_retrieval_relevance.router)
    app.include_router(context_retrieval_relevance.public_router)

    # Platform Core v4.13.0 — Claim Alignment, Agreement & Contradiction Intelligence
    app.include_router(claim_alignment_agreement_contradiction.router)
    app.include_router(claim_alignment_agreement_contradiction.public_router)

    # Platform Core v4.14.0 — Evidence-Context Integration Layer
    app.include_router(evidence_context_integration.router)
    app.include_router(evidence_context_integration.public_router)

    # Platform Core v4.15.0 — Contextual Causal Language & Mechanism Intelligence
    app.include_router(contextual_causal_language_mechanism.router)
    app.include_router(contextual_causal_language_mechanism.public_router)

    # Platform Core v4.16.0 — Narrative, Framing & Perspective Intelligence
    app.include_router(narrative_framing_perspective.router)
    app.include_router(narrative_framing_perspective.public_router)

    # Platform Core v4.17.0 — Cross-Source Semantic Reconciliation Engine
    app.include_router(cross_source_semantic_reconciliation.router)
    app.include_router(cross_source_semantic_reconciliation.public_router)

    # Platform Core v4.18.0 — Contextual Hypothesis & Competing Explanation Objects
    app.include_router(contextual_hypothesis_competing_explanations.router)
    app.include_router(contextual_hypothesis_competing_explanations.public_router)

    # Platform Core v4.19.0 — Semantic Synthesis & Research Answer Object
    app.include_router(semantic_synthesis_research_answer.router)
    app.include_router(semantic_synthesis_research_answer.public_router)

    # Platform Core v4.20.0 — Unified Contextual Reasoning Runtime
    app.include_router(unified_contextual_reasoning_runtime.router)
    app.include_router(unified_contextual_reasoning_runtime.public_router)

    # Platform Core v4.20.1 — External Provider Registry Contract
    app.include_router(external_provider_registry.router)
    app.include_router(external_provider_registry.public_router)
    from .routers import research_sources as research_sources_router  # SC-RESEARCH-SOURCES-01 (404 unless enabled)
    app.include_router(research_sources_router.router)

    @app.middleware("http")
    async def _research_source_response_headers(request, call_next):
        # A09: every research-source response, including 404/422/503 and validation errors, is non-indexable and
        # never cached; the same for research connectors' ingest route (operator-only).
        response = await call_next(request)
        path = request.url.path
        if path.startswith("/v1/research-sources") or (
                path.startswith("/v1/live/connectors/") and path.endswith("/ingest")
                and path.split("/")[4].split(".")[0] in ("govinfo", "courtlistener", "recap")):
            for key, value in research_sources_router.HEADERS.items():
                response.headers[key] = value
        return response

    # Platform Core v4.20.2 — Computational Provider Contract
    app.include_router(computational_provider_contract.router)
    app.include_router(computational_provider_contract.public_router)

    # Platform Core v4.21.0 — Parameterized Connector Execution Profiles
    app.include_router(connector_execution_profiles.router)
    app.include_router(connector_execution_profiles.public_router)
    return app


app = create_app()
