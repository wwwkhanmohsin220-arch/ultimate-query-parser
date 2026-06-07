from datetime import datetime
import json
from core.Query_corrector import DynamicQueryCorrector
from core.entity_parser import EntityParser

class QueryIntegrator:
    """
    Combines query normalization + entity/domain parsing into one unified pipeline.
    """

    def __init__(self):
        print("🔄 Initializing QueryIntegrator...")
        self.corrector = DynamicQueryCorrector()
        self.entity_parser = EntityParser()
        print("✅ QueryIntegrator initialized successfully.\n")

    @staticmethod
    def _validate_integrate_payload(obj: dict) -> None:
        # ---- Top-level checks ----
        assert isinstance(obj, dict), "Result must be a dict"
        required_top = [
            "timestamp",
            "original_query",
            "corrected_query",
            "segments",
            "metadata_summary",
            "domain_count",
        ]
        for k in required_top:
            assert k in obj, f"Missing top-level key: {k}"

        assert isinstance(obj["segments"], list), "'segments' must be a list"
        assert isinstance(obj["metadata_summary"], dict), "'metadata_summary' must be a dict"
        assert isinstance(obj["domain_count"], int), "'domain_count' must be an int"

        # ---- Segment checks ----
        required_seg = [
            "text",
            "domain",
            "confidence",
            "metadata_fields",
            "entities",
            "all_domain_scores",
        ]
        for i, seg in enumerate(obj["segments"]):
            assert isinstance(seg, dict), f"segment[{i}] must be a dict"
            for k in required_seg:
                assert k in seg, f"segment[{i}] missing key: {k}"
            assert isinstance(seg["metadata_fields"], list), f"segment[{i}].metadata_fields must be a list"
            assert isinstance(seg["entities"], dict), f"segment[{i}].entities must be a dict"
            assert isinstance(seg["all_domain_scores"], dict), f"segment[{i}].all_domain_scores must be a dict"

    def integrate_all(self, query: str) -> dict:
        print("\n" + "=" * 60)
        print(f"🧠 Processing Query: {query}")
        print("=" * 60)

        # 1) Normalize + correct query
        corrected = self.corrector.correct_query(query)
        corrected_query = corrected["corrected_query"] if isinstance(corrected, dict) else corrected
        print(f"✅ Corrected Query: {corrected_query}")

        # 2) Parse with EntityParser
        entity_results = self.entity_parser.segment_query_by_domain(corrected_query)

        # 3) Combine
        integrated = {
            "timestamp": datetime.now().isoformat(),
            "original_query": query,
            "corrected_query": corrected_query,
            "segments": entity_results.get("segments", []),
            "metadata_summary": entity_results.get("metadata_summary", {}),
            "domain_count": entity_results.get("domain_count", 0),
        }

        # 4) Validate
        self._validate_integrate_payload(integrated)

        print(f"📊 Integration Complete → {integrated['domain_count']} domains detected\n")
        return integrated

# === TEST RUN ===
if __name__ == "__main__":
    integrator = QueryIntegrator()
    test_queries = [
        "pyton develper jobs in lahore with high salry ,links ,url,and price of iphoen15 and anime websites",
        "price of iphone 14 and weather in karachi",
        "ai news and current time in london"
    ]
    for q in test_queries:
        result = integrator.integrate_all(q)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        print("-" * 60 + "\n")
