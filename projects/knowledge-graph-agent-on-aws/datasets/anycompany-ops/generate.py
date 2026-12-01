#!/usr/bin/env python3
"""Generate the AnyCompany platform-engineering sample dataset.

Everything here is FICTIONAL: AnyCompany, its teams, services, engineers,
incidents and runbooks are invented for this sample. The output is a set of
plain CSV files shaped like an export from a CMDB / service catalog / incident
tracker — the kind of tabular data most teams already have — which
``graph.yaml`` then maps onto nodes and relationships.

Deterministic: re-running produces byte-identical files.

    python datasets/anycompany-ops/generate.py      # writes data/*.csv
"""

from __future__ import annotations

import csv
from pathlib import Path

OUT = Path(__file__).resolve().parent / "data"

BUSINESS_UNITS = [
    ("commerce", "Commerce", "Customer-facing shopping experience: storefront, catalog, cart and orders."),
    ("payments", "Payments", "Money movement: payment processing, fraud prevention and billing."),
    ("platform", "Platform", "Shared infrastructure, reliability, identity and developer tooling."),
    ("data", "Data & ML", "Event streaming, data lake, machine-learning platform and analytics."),
]

# team_id, name, business unit, slack channel
TEAMS = [
    ("storefront", "Storefront", "commerce"),
    ("catalog", "Catalog & Search", "commerce"),
    ("checkout", "Checkout & Orders", "commerce"),
    ("payments-core", "Payments Core", "payments"),
    ("fraud", "Fraud & Risk", "payments"),
    ("billing", "Billing", "payments"),
    ("infra", "Cloud Infrastructure", "platform"),
    ("sre", "Site Reliability", "platform"),
    ("identity", "Identity & Access", "platform"),
    ("devex", "Developer Experience", "platform"),
    ("messaging", "Messaging", "platform"),
    ("data-platform", "Data Platform", "data"),
    ("ml-platform", "ML Platform", "data"),
    ("analytics", "Analytics", "data"),
]

# name, owner team, tier (1 = customer-facing critical), lifecycle, language, description
SERVICES = [
    ("storefront-web", "storefront", 1, "production", "TypeScript", "Customer-facing web storefront, server-side rendered."),
    ("mobile-bff", "storefront", 1, "production", "Kotlin", "Backend-for-frontend that serves the iOS and Android apps."),
    ("content-api", "storefront", 2, "production", "Python", "Marketing content and banners from the headless CMS."),
    ("product-catalog-api", "catalog", 1, "production", "Java", "Source of truth for products, variants and images."),
    ("search-api", "catalog", 1, "production", "Java", "Product search and autocomplete over OpenSearch."),
    ("recommendations-api", "catalog", 2, "production", "Python", "Personalized product recommendations for the home and product pages."),
    ("catalog-ingest", "catalog", 3, "production", "Python", "Nightly ingestion of supplier product feeds."),
    ("legacy-search", "catalog", 2, "retired", "PHP", "Old Solr-based product search, replaced by search-api in 2025."),
    ("cart-api", "checkout", 1, "production", "Go", "Shopping cart storage and line-item pricing."),
    ("checkout-api", "checkout", 1, "production", "Go", "Orchestrates checkout: pricing, payment authorization and order creation."),
    ("order-service", "checkout", 1, "production", "Java", "Order lifecycle from creation to fulfillment."),
    ("inventory-service", "checkout", 1, "production", "Java", "Stock levels and reservations per warehouse."),
    ("pricing-service", "checkout", 1, "production", "Go", "Computes prices, currency conversion and price rules."),
    ("promotions-service", "checkout", 2, "production", "Python", "Coupons, bundles and promotional discounts."),
    ("shipping-quotes", "checkout", 2, "deprecated", "Python", "Carrier shipping quotes; being folded into order-service."),
    ("legacy-cart", "checkout", 1, "retired", "PHP", "Original monolith cart, retired after the cart-api migration."),
    ("payments-api", "payments-core", 1, "production", "Java", "Payment intents, authorization and capture."),
    ("payment-gateway", "payments-core", 1, "production", "Go", "Adapter to external card processors and wallets."),
    ("ledger-service", "payments-core", 1, "production", "Java", "Double-entry ledger of all money movement."),
    ("refunds-service", "payments-core", 2, "production", "Java", "Refunds and partial refunds."),
    ("payouts-service", "payments-core", 2, "deprecated", "Go", "Merchant payouts; moving to a managed provider."),
    ("fraud-scoring", "fraud", 1, "production", "Python", "Real-time fraud score for every payment attempt."),
    ("risk-rules-engine", "fraud", 1, "production", "Java", "Deterministic risk rules evaluated alongside the fraud score."),
    ("chargeback-service", "fraud", 2, "production", "Python", "Dispute and chargeback handling with evidence uploads."),
    ("invoice-service", "billing", 2, "production", "Java", "Invoice generation and delivery."),
    ("subscription-billing", "billing", 2, "production", "Kotlin", "Recurring subscription plans and renewals."),
    ("tax-calculator", "billing", 2, "production", "Go", "Sales tax and VAT calculation by jurisdiction."),
    ("api-gateway", "infra", 1, "production", "Go", "Edge API gateway: routing, TLS termination and rate limiting."),
    ("config-service", "infra", 1, "production", "Go", "Dynamic configuration and feature flags."),
    ("secrets-broker", "infra", 1, "production", "Go", "Issues short-lived credentials and rotates secrets."),
    ("observability-pipeline", "sre", 2, "production", "Go", "Collects metrics, logs and traces from every service."),
    ("alert-router", "sre", 2, "production", "Python", "Routes alerts to the right on-call engineer."),
    ("status-page", "sre", 3, "production", "TypeScript", "Public status page."),
    ("auth-service", "identity", 1, "production", "Java", "OAuth2 / OIDC token issuance and session management."),
    ("user-profile-api", "identity", 1, "production", "Kotlin", "Customer profiles, addresses and preferences."),
    ("permissions-service", "identity", 1, "production", "Go", "Fine-grained authorization checks."),
    ("legacy-sso", "identity", 2, "retired", "Java", "SAML single sign-on, replaced by auth-service."),
    ("ci-runner-fleet", "devex", 3, "production", "Go", "Autoscaling CI build runners."),
    ("artifact-registry", "devex", 3, "production", "Go", "Container images and build artifacts."),
    ("dev-portal", "devex", 3, "production", "TypeScript", "Internal developer portal and service catalog UI."),
    ("notification-service", "messaging", 2, "production", "Python", "Fans out email, SMS and push notifications."),
    ("email-sender", "messaging", 2, "production", "Python", "Transactional email delivery."),
    ("sms-gateway", "messaging", 2, "production", "Go", "SMS delivery, including one-time passcodes."),
    ("event-bus", "data-platform", 1, "production", "Java", "Kafka-based event backbone shared by every domain."),
    ("data-lake-ingest", "data-platform", 2, "production", "Python", "Lands events and snapshots in the S3 data lake."),
    ("cdc-connector", "data-platform", 2, "production", "Java", "Change-data-capture from OLTP databases into the event bus."),
    ("feature-store", "ml-platform", 2, "production", "Python", "Online and offline ML features."),
    ("model-serving", "ml-platform", 1, "production", "Python", "Hosts online inference endpoints for ML models."),
    ("reporting-api", "analytics", 3, "production", "Python", "Aggregated business reports."),
    ("bi-dashboards", "analytics", 3, "production", "TypeScript", "Internal BI dashboards."),
]

# (service, depends_on, kind)
DEPENDENCIES = [
    ("storefront-web", "product-catalog-api", "sync"),
    ("storefront-web", "search-api", "sync"),
    ("storefront-web", "recommendations-api", "sync"),
    ("storefront-web", "cart-api", "sync"),
    ("storefront-web", "content-api", "sync"),
    ("storefront-web", "auth-service", "sync"),
    ("storefront-web", "user-profile-api", "sync"),
    ("mobile-bff", "product-catalog-api", "sync"),
    ("mobile-bff", "search-api", "sync"),
    ("mobile-bff", "cart-api", "sync"),
    ("mobile-bff", "checkout-api", "sync"),
    ("mobile-bff", "auth-service", "sync"),
    ("mobile-bff", "user-profile-api", "sync"),
    ("api-gateway", "auth-service", "sync"),
    ("content-api", "config-service", "sync"),
    ("search-api", "product-catalog-api", "sync"),
    ("recommendations-api", "feature-store", "sync"),
    ("recommendations-api", "model-serving", "sync"),
    ("recommendations-api", "product-catalog-api", "sync"),
    ("catalog-ingest", "product-catalog-api", "sync"),
    ("catalog-ingest", "data-lake-ingest", "async"),
    ("legacy-search", "product-catalog-api", "sync"),
    ("cart-api", "product-catalog-api", "sync"),
    ("cart-api", "pricing-service", "sync"),
    ("checkout-api", "cart-api", "sync"),
    ("checkout-api", "pricing-service", "sync"),
    ("checkout-api", "promotions-service", "sync"),
    ("checkout-api", "inventory-service", "sync"),
    ("checkout-api", "payments-api", "sync"),
    ("checkout-api", "order-service", "sync"),
    ("checkout-api", "fraud-scoring", "sync"),
    ("checkout-api", "tax-calculator", "sync"),
    ("checkout-api", "auth-service", "sync"),
    ("checkout-api", "shipping-quotes", "sync"),
    ("order-service", "inventory-service", "sync"),
    ("order-service", "event-bus", "async"),
    ("order-service", "notification-service", "async"),
    ("inventory-service", "event-bus", "async"),
    ("pricing-service", "product-catalog-api", "sync"),
    ("pricing-service", "config-service", "sync"),
    ("promotions-service", "pricing-service", "sync"),
    ("promotions-service", "config-service", "sync"),
    ("shipping-quotes", "config-service", "sync"),
    ("legacy-cart", "product-catalog-api", "sync"),
    ("legacy-cart", "pricing-service", "sync"),
    ("payments-api", "payment-gateway", "sync"),
    ("payments-api", "ledger-service", "sync"),
    ("payments-api", "fraud-scoring", "sync"),
    ("payments-api", "risk-rules-engine", "sync"),
    ("payments-api", "secrets-broker", "sync"),
    ("payments-api", "event-bus", "async"),
    ("payment-gateway", "secrets-broker", "sync"),
    ("payment-gateway", "config-service", "sync"),
    ("ledger-service", "event-bus", "async"),
    ("refunds-service", "payments-api", "sync"),
    ("refunds-service", "ledger-service", "sync"),
    ("refunds-service", "notification-service", "async"),
    ("payouts-service", "ledger-service", "sync"),
    ("payouts-service", "payment-gateway", "sync"),
    ("fraud-scoring", "feature-store", "sync"),
    ("fraud-scoring", "model-serving", "sync"),
    ("fraud-scoring", "risk-rules-engine", "sync"),
    ("risk-rules-engine", "config-service", "sync"),
    ("chargeback-service", "payments-api", "sync"),
    ("chargeback-service", "ledger-service", "sync"),
    ("invoice-service", "ledger-service", "sync"),
    ("invoice-service", "tax-calculator", "sync"),
    ("invoice-service", "notification-service", "async"),
    ("subscription-billing", "payments-api", "sync"),
    ("subscription-billing", "invoice-service", "sync"),
    ("tax-calculator", "config-service", "sync"),
    ("auth-service", "permissions-service", "sync"),
    ("auth-service", "secrets-broker", "sync"),
    ("user-profile-api", "permissions-service", "sync"),
    ("legacy-sso", "user-profile-api", "sync"),
    ("notification-service", "email-sender", "sync"),
    ("notification-service", "sms-gateway", "sync"),
    ("notification-service", "user-profile-api", "sync"),
    ("email-sender", "secrets-broker", "sync"),
    ("sms-gateway", "secrets-broker", "sync"),
    ("observability-pipeline", "event-bus", "async"),
    ("alert-router", "notification-service", "sync"),
    ("alert-router", "observability-pipeline", "sync"),
    ("dev-portal", "auth-service", "sync"),
    ("dev-portal", "artifact-registry", "sync"),
    ("ci-runner-fleet", "artifact-registry", "sync"),
    ("ci-runner-fleet", "secrets-broker", "sync"),
    ("data-lake-ingest", "event-bus", "async"),
    ("cdc-connector", "event-bus", "async"),
    ("feature-store", "event-bus", "async"),
    ("model-serving", "feature-store", "sync"),
    ("reporting-api", "data-lake-ingest", "sync"),
    ("bi-dashboards", "reporting-api", "sync"),
    ("bi-dashboards", "auth-service", "sync"),
]

TECHNOLOGIES = [
    ("postgresql", "PostgreSQL", "database"),
    ("aurora-mysql", "Aurora MySQL", "database"),
    ("dynamodb", "DynamoDB", "database"),
    ("redis", "Redis", "cache"),
    ("kafka", "Kafka", "streaming"),
    ("opensearch", "OpenSearch", "search"),
    ("solr", "Solr", "search"),
    ("s3", "S3", "storage"),
    ("sqs", "SQS", "queue"),
    ("eks", "EKS", "compute"),
    ("lambda", "Lambda", "compute"),
    ("sagemaker", "SageMaker", "ml"),
]

SERVICE_TECH = {
    "storefront-web": ["eks", "redis"],
    "mobile-bff": ["eks"],
    "content-api": ["lambda", "dynamodb"],
    "product-catalog-api": ["postgresql", "redis", "eks"],
    "search-api": ["opensearch", "eks"],
    "recommendations-api": ["eks", "redis"],
    "catalog-ingest": ["lambda", "s3"],
    "legacy-search": ["solr"],
    "cart-api": ["dynamodb", "redis", "eks"],
    "checkout-api": ["eks"],
    "order-service": ["aurora-mysql", "kafka", "eks"],
    "inventory-service": ["postgresql", "kafka", "eks"],
    "pricing-service": ["redis", "eks"],
    "promotions-service": ["postgresql", "eks"],
    "shipping-quotes": ["lambda"],
    "legacy-cart": ["aurora-mysql"],
    "payments-api": ["aurora-mysql", "kafka", "sqs", "eks"],
    "payment-gateway": ["eks"],
    "ledger-service": ["postgresql", "kafka", "eks"],
    "refunds-service": ["postgresql", "sqs"],
    "payouts-service": ["postgresql", "sqs"],
    "fraud-scoring": ["sagemaker", "dynamodb", "kafka"],
    "risk-rules-engine": ["dynamodb", "eks"],
    "chargeback-service": ["postgresql", "s3"],
    "invoice-service": ["postgresql", "s3", "sqs"],
    "subscription-billing": ["postgresql", "eks"],
    "tax-calculator": ["redis", "lambda"],
    "api-gateway": ["eks", "redis"],
    "config-service": ["dynamodb", "eks"],
    "secrets-broker": ["dynamodb", "lambda"],
    "observability-pipeline": ["kafka", "s3", "opensearch"],
    "alert-router": ["lambda", "sqs"],
    "status-page": ["s3", "lambda"],
    "auth-service": ["dynamodb", "redis", "eks"],
    "user-profile-api": ["dynamodb", "eks"],
    "permissions-service": ["dynamodb", "redis"],
    "legacy-sso": ["aurora-mysql"],
    "ci-runner-fleet": ["eks", "s3"],
    "artifact-registry": ["s3"],
    "dev-portal": ["eks", "postgresql"],
    "notification-service": ["sqs", "lambda"],
    "email-sender": ["sqs", "lambda"],
    "sms-gateway": ["sqs", "lambda"],
    "event-bus": ["kafka"],
    "data-lake-ingest": ["s3", "kafka", "lambda"],
    "cdc-connector": ["kafka", "eks"],
    "feature-store": ["dynamodb", "s3"],
    "model-serving": ["sagemaker"],
    "reporting-api": ["lambda", "s3"],
    "bi-dashboards": ["eks"],
}

# 3 fictional engineers per team (first entry is the engineering manager).
ENGINEER_NAMES = [
    "Minji Park", "Daniel Cho", "Priya Raman",
    "Seojun Lee", "Hannah Weber", "Mateo Alvarez",
    "Jiwoo Kim", "Olivia Brown", "Kenji Sato",
    "Yuna Choi", "Liam O'Connor", "Aisha Bello",
    "Dohyun Jung", "Sofia Rossi", "Arjun Mehta",
    "Haeun Yoon", "Noah Fischer", "Mei Lin",
    "Jaehyun Han", "Emma Dubois", "Lucas Silva",
    "Soyeon Kang", "Ethan Nguyen", "Fatima Khan",
    "Minho Shin", "Chloe Martin", "Tomasz Nowak",
    "Eunji Lim", "Samuel Okafor", "Isabella Costa",
    "Taeyang Song", "Grace Wilson", "Ravi Iyer",
    "Nari Baek", "Jonas Berg", "Camila Torres",
    "Hyunwoo Oh", "Zoe Taylor", "Omar Haddad",
    "Sora Ahn", "Ben Carter", "Ana Petrova",
]

# incident_id, title, severity, status, started_at (UTC), duration_minutes, summary, [(service, impact)]
INCIDENTS = [
    ("INC-2025-0031", "Legacy cart sessions lost during deploy", "SEV2", "resolved", "2025-06-03T14:20:00Z", 95,
     "A rolling deploy of the monolith cart flushed session storage; customers lost cart contents.",
     [("legacy-cart", "root_cause"), ("storefront-web", "degraded")]),
    ("INC-2025-0058", "Search degraded on Black Friday 2025", "SEV2", "resolved", "2025-11-28T01:05:00Z", 180,
     "Solr replicas could not keep up with Black Friday query volume; search timeouts on the storefront.",
     [("legacy-search", "root_cause"), ("storefront-web", "degraded"), ("mobile-bff", "degraded")]),
    ("INC-2026-0004", "Auth token issuance failing after secrets rotation", "SEV1", "resolved", "2026-01-09T07:42:00Z", 64,
     "An automated secret rotation published a malformed signing key; token issuance failed and logins broke.",
     [("secrets-broker", "root_cause"), ("auth-service", "outage"), ("storefront-web", "degraded"),
      ("mobile-bff", "degraded"), ("api-gateway", "degraded")]),
    ("INC-2026-0012", "Checkout failures from ledger connection pool exhaustion", "SEV1", "resolved", "2026-02-14T18:03:00Z", 52,
     "A slow ledger query held connections; the pool exhausted and payment capture failed, blocking checkout.",
     [("ledger-service", "root_cause"), ("payments-api", "outage"), ("checkout-api", "outage"),
      ("refunds-service", "degraded")]),
    ("INC-2026-0019", "Search latency spike after OpenSearch node replacement", "SEV2", "resolved", "2026-03-02T10:15:00Z", 41,
     "Shard rebalancing after a node replacement doubled p99 search latency.",
     [("search-api", "root_cause"), ("storefront-web", "degraded"), ("mobile-bff", "degraded")]),
    ("INC-2026-0023", "Recommendation widgets empty", "SEV3", "resolved", "2026-03-11T05:30:00Z", 120,
     "The feature store's online table stopped refreshing; recommendations fell back to empty lists.",
     [("feature-store", "root_cause"), ("recommendations-api", "degraded")]),
    ("INC-2026-0027", "Kafka consumer lag delays order confirmations", "SEV2", "resolved", "2026-03-20T12:48:00Z", 73,
     "A partition reassignment left consumers lagging; order confirmation emails were delayed by up to an hour.",
     [("event-bus", "root_cause"), ("order-service", "degraded"), ("notification-service", "degraded")]),
    ("INC-2026-0031", "Card authorization timeouts at external processor", "SEV2", "resolved", "2026-04-04T16:22:00Z", 38,
     "A processor-side incident caused authorization timeouts; the gateway's failover was slow to trigger.",
     [("payment-gateway", "root_cause"), ("payments-api", "degraded"), ("checkout-api", "degraded")]),
    ("INC-2026-0036", "Tax calculation returned stale rates", "SEV3", "resolved", "2026-04-18T09:00:00Z", 300,
     "The rate-table cache was not invalidated after a quarterly update.",
     [("tax-calculator", "root_cause"), ("invoice-service", "degraded"), ("checkout-api", "degraded")]),
    ("INC-2026-0040", "Inventory oversell during flash sale", "SEV1", "resolved", "2026-05-01T00:02:00Z", 47,
     "Reservation races under flash-sale load oversold limited stock.",
     [("inventory-service", "root_cause"), ("order-service", "degraded"), ("checkout-api", "degraded")]),
    ("INC-2026-0044", "Fraud model false-positive surge blocked payments", "SEV2", "resolved", "2026-05-15T13:37:00Z", 58,
     "A newly deployed fraud model version scored legitimate payments as high risk.",
     [("model-serving", "root_cause"), ("fraud-scoring", "degraded"), ("payments-api", "degraded")]),
    ("INC-2026-0047", "Transactional email delivery delays", "SEV3", "resolved", "2026-05-27T08:10:00Z", 150,
     "The email provider throttled the sending domain after a reputation dip.",
     [("email-sender", "root_cause"), ("notification-service", "degraded")]),
    ("INC-2026-0052", "Config push broke pricing rules", "SEV2", "resolved", "2026-06-09T11:55:00Z", 29,
     "A feature-flag change with an invalid rule expression was pushed to all regions at once.",
     [("config-service", "root_cause"), ("pricing-service", "degraded"), ("promotions-service", "degraded"),
      ("cart-api", "degraded")]),
    ("INC-2026-0055", "Status page not updating", "SEV3", "resolved", "2026-06-21T19:40:00Z", 85,
     "The status page's publish job failed silently.",
     [("status-page", "root_cause")]),
    ("INC-2026-0058", "Duplicate refund payouts", "SEV2", "resolved", "2026-07-02T15:05:00Z", 110,
     "A retry bug in refunds-service posted some refunds to the ledger twice.",
     [("refunds-service", "root_cause"), ("ledger-service", "degraded")]),
    ("INC-2026-0061", "CI runners out of disk", "SEV3", "resolved", "2026-07-14T03:25:00Z", 200,
     "Image layer caches filled runner disks; builds queued for hours.",
     [("ci-runner-fleet", "root_cause"), ("artifact-registry", "degraded")]),
    ("INC-2026-0064", "Observability pipeline dropped logs", "SEV2", "resolved", "2026-07-30T22:10:00Z", 66,
     "A collector config change dropped logs from half the fleet; alerts went quiet.",
     [("observability-pipeline", "root_cause"), ("alert-router", "degraded")]),
    ("INC-2026-0068", "Ledger replication lag", "SEV1", "resolved", "2026-08-12T06:50:00Z", 94,
     "Ledger read replicas fell hours behind; balances and invoices showed stale amounts.",
     [("ledger-service", "root_cause"), ("payments-api", "degraded"), ("invoice-service", "degraded"),
      ("chargeback-service", "degraded")]),
    ("INC-2026-0071", "Promotions not applied to bundles", "SEV3", "resolved", "2026-08-25T10:30:00Z", 240,
     "A bundle-discount regression skipped promotions for multi-item bundles.",
     [("promotions-service", "root_cause"), ("checkout-api", "degraded")]),
    ("INC-2026-0074", "Product images missing after catalog ingest failure", "SEV2", "resolved", "2026-09-03T04:12:00Z", 130,
     "A supplier feed schema change made ingestion skip image URLs.",
     [("catalog-ingest", "root_cause"), ("product-catalog-api", "degraded"), ("storefront-web", "degraded")]),
    ("INC-2026-0077", "SMS one-time passcodes delayed for one carrier", "SEV3", "resolved", "2026-09-17T17:45:00Z", 75,
     "A carrier-side routing change delayed OTP messages.",
     [("sms-gateway", "root_cause"), ("notification-service", "degraded")]),
    ("INC-2026-0080", "Permission checks timing out", "SEV2", "resolved", "2026-10-02T09:20:00Z", 33,
     "A cache eviction storm sent every authorization check to the database.",
     [("permissions-service", "root_cause"), ("auth-service", "degraded"), ("user-profile-api", "degraded")]),
    ("INC-2026-0083", "BI dashboards stale for two days", "SEV3", "resolved", "2026-10-11T07:00:00Z", 2880,
     "A data-lake partition job failed over a weekend.",
     [("data-lake-ingest", "root_cause"), ("reporting-api", "degraded"), ("bi-dashboards", "degraded")]),
    ("INC-2026-0086", "API gateway rate limiter misconfiguration", "SEV2", "resolved", "2026-10-24T12:00:00Z", 22,
     "A rate-limit change throttled mobile app traffic.",
     [("api-gateway", "root_cause"), ("mobile-bff", "degraded")]),
    ("INC-2026-0089", "CDC connector stalled", "SEV2", "resolved", "2026-11-05T02:30:00Z", 160,
     "Change-data-capture stopped after a database failover; downstream tables went stale.",
     [("cdc-connector", "root_cause"), ("data-lake-ingest", "degraded")]),
    ("INC-2026-0092", "Chargeback evidence uploads failing", "SEV3", "monitoring", "2026-11-19T14:40:00Z", 90,
     "Evidence uploads failed with a storage permission error.",
     [("chargeback-service", "root_cause")]),
    ("INC-2026-0095", "Cart throttling during Black Friday 2026", "SEV1", "monitoring", "2026-11-27T00:15:00Z", 43,
     "Cart table writes were throttled at peak; checkout failed for a share of customers.",
     [("cart-api", "root_cause"), ("checkout-api", "outage"), ("storefront-web", "degraded"),
      ("mobile-bff", "degraded")]),
    ("INC-2026-0096", "Subscription renewals double-invoiced", "SEV3", "open", "2026-11-28T09:05:00Z", 0,
     "Some renewals generated two invoices; investigation ongoing.",
     [("subscription-billing", "root_cause"), ("invoice-service", "degraded")]),
]

# runbook_id, title, status, last_reviewed, [services]
RUNBOOKS = [
    ("RB-101", "Storefront: elevated 5xx triage", "published", "2026-09-01", ["storefront-web"]),
    ("RB-102", "Product catalog: database failover", "published", "2026-06-15", ["product-catalog-api"]),
    ("RB-103", "Search: OpenSearch cluster health and shard rebalancing", "published", "2026-03-10", ["search-api"]),
    ("RB-104", "Cart: DynamoDB throttling response", "draft", "2026-11-28", ["cart-api"]),
    ("RB-105", "Checkout: degraded dependency playbook", "published", "2026-08-30", ["checkout-api"]),
    ("RB-106", "Orders: stuck order reconciliation", "published", "2026-05-20", ["order-service"]),
    ("RB-107", "Inventory: reservation drift and oversell recovery", "published", "2026-05-03", ["inventory-service"]),
    ("RB-108", "Pricing: rule rollback", "archived", "2024-11-02", ["pricing-service"]),
    ("RB-109", "Payments: authorization failure triage", "published", "2026-04-06", ["payments-api", "payment-gateway"]),
    ("RB-110", "Ledger: connection pool exhaustion", "published", "2026-02-16", ["ledger-service"]),
    ("RB-111", "Ledger: replica lag", "published", "2026-08-14", ["ledger-service"]),
    ("RB-112", "Fraud: disable a bad model version", "published", "2026-05-16", ["fraud-scoring"]),
    ("RB-113", "API gateway: rate limit rollback", "published", "2026-10-25", ["api-gateway"]),
    ("RB-114", "Config: emergency flag revert", "published", "2026-06-10", ["config-service"]),
    ("RB-115", "Secrets: failed rotation recovery", "published", "2026-01-12", ["secrets-broker", "auth-service"]),
    ("RB-116", "Auth: login failure triage", "published", "2026-07-07", ["auth-service"]),
    ("RB-117", "Permissions: cache warm-up", "draft", "2026-10-03", ["permissions-service"]),
    ("RB-118", "Kafka consumer lag triage", "published", "2026-03-21", ["event-bus", "order-service"]),
    ("RB-119", "Notifications: provider failover", "published", "2026-05-28", ["notification-service", "email-sender", "sms-gateway"]),
    ("RB-120", "Observability: collector rollback", "published", "2026-07-31", ["observability-pipeline"]),
    ("RB-121", "Data lake: backfill a failed partition", "published", "2026-10-13", ["data-lake-ingest"]),
    ("RB-122", "CDC: restart after database failover", "published", "2026-11-06", ["cdc-connector"]),
    ("RB-123", "Refunds: reconcile duplicate ledger postings", "published", "2026-07-03", ["refunds-service"]),
    ("RB-124", "CI: clean runner disks", "published", "2026-07-15", ["ci-runner-fleet"]),
    ("RB-125", "Legacy search: Solr replica rebuild", "archived", "2025-02-01", ["legacy-search"]),
    ("RB-126", "Tax: flush the rate-table cache", "published", "2026-04-19", ["tax-calculator"]),
    ("RB-127", "Feature store: online table refresh", "published", "2026-03-12", ["feature-store", "recommendations-api"]),
]

ROLES = ["engineering manager", "senior engineer", "engineer"]


def _write(name: str, header: list[str], rows: list[list]) -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    with open(OUT / name, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh, lineterminator="\n")
        w.writerow(header)
        w.writerows(rows)
    print(f"  {name:28s} {len(rows):4d} rows")


def main() -> None:
    svc = {s[0]: s for s in SERVICES}
    tier = {s[0]: s[2] for s in SERVICES}

    _write("business_units.csv", ["bu_id", "name", "description"], [list(b) for b in BUSINESS_UNITS])
    _write(
        "teams.csv",
        ["team_id", "name", "business_unit_id", "slack_channel"],
        [[t, n, bu, f"#team-{t}"] for t, n, bu in TEAMS],
    )
    _write(
        "services.csv",
        ["service_id", "name", "owner_team_id", "tier", "lifecycle", "language", "description", "repo_url"],
        [
            [n, n, team, t, life, lang, desc, f"https://git.anycompany.example/{team}/{n}"]
            for n, team, t, life, lang, desc in SERVICES
        ],
    )
    dep_rows = []
    for a, b, kind in DEPENDENCIES:
        assert a in svc and b in svc, (a, b)
        # A sync call into a tier-1 service is on the critical path.
        critical = "true" if kind == "sync" and tier[b] == 1 else "false"
        dep_rows.append([a, b, kind, critical])
    _write("service_dependencies.csv", ["service_id", "depends_on_service_id", "kind", "critical"], dep_rows)

    _write("technologies.csv", ["tech_id", "name", "category"], [list(t) for t in TECHNOLOGIES])
    tech_ids = {t[0] for t in TECHNOLOGIES}
    st_rows = []
    for s, techs in SERVICE_TECH.items():
        assert s in svc, s
        for t in techs:
            assert t in tech_ids, t
            st_rows.append([s, t])
    _write("service_technologies.csv", ["service_id", "tech_id"], st_rows)

    # Engineers: 3 per team, in team order.
    eng_rows, members = [], {}
    for i, name in enumerate(ENGINEER_NAMES):
        team = TEAMS[i // 3][0]
        eid = f"e{i + 1:03d}"
        handle = name.lower().replace("'", "").replace(" ", ".")
        eng_rows.append([eid, name, f"{handle}@anycompany.example", ROLES[i % 3], team])
        members.setdefault(team, []).append(eid)
    _write("engineers.csv", ["engineer_id", "full_name", "email", "role", "team_id"], eng_rows)

    # On-call: every non-retired tier-1 service has a current primary (senior
    # engineer) and secondary (engineer) from its owning team. The manager held
    # the primary pager in the previous rotation, kept as an inactive record.
    oc_rows = []
    for n, team, t, life, _lang, _desc in SERVICES:
        if t != 1 or life == "retired":
            continue
        em, senior, eng = members[team]
        oc_rows.append([senior, n, "primary", "true"])
        oc_rows.append([eng, n, "secondary", "true"])
        oc_rows.append([em, n, "primary", "false"])
    _write("oncall_rotations.csv", ["engineer_id", "service_id", "rotation", "active"], oc_rows)

    _write(
        "incidents.csv",
        ["incident_id", "title", "severity", "status", "started_at", "duration_minutes", "summary"],
        [[i, ti, sev, st, ts, dur, summ] for i, ti, sev, st, ts, dur, summ, _ in INCIDENTS],
    )
    imp_rows = []
    for inc in INCIDENTS:
        for s, impact in inc[7]:
            assert s in svc, s
            imp_rows.append([inc[0], s, impact])
    _write("incident_impacts.csv", ["incident_id", "service_id", "impact"], imp_rows)

    _write(
        "runbooks.csv",
        ["runbook_id", "title", "status", "last_reviewed", "url"],
        [[r, ti, st, rev, f"https://wiki.anycompany.example/runbooks/{r}"] for r, ti, st, rev, _ in RUNBOOKS],
    )
    rs_rows = []
    for r, *_rest, services in RUNBOOKS:
        for s in services:
            assert s in svc, s
            rs_rows.append([r, s])
    _write("runbook_services.csv", ["runbook_id", "service_id"], rs_rows)


if __name__ == "__main__":
    main()
