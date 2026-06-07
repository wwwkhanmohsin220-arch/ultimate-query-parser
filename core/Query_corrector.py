from typing import List, Dict, Set, Tuple, Optional
from pathlib import Path
import re
import json
import torch
from collections import defaultdict
from sentence_transformers import SentenceTransformer, util
from spellchecker import SpellChecker
from transformers import AutoTokenizer, AutoModelForSeq2SeqLM

try:
    import jellyfish
    JELLYFISH_AVAILABLE = True
except ImportError:
    JELLYFISH_AVAILABLE = False


class DynamicQueryCorrector:
    def __init__(self, enable_flan_t5: bool = False):
        # =============== Base Paths ===============
        base_path = Path(__file__).parent / "data"
        domain_path = base_path / "domain_keyword.json"
        protected_path = base_path / "protected_word.json"
        learned_vocab_path = base_path / "learned_vocab.json"

        # =============== Embedding & Spell ===============
        self.embedding_model = SentenceTransformer("all-MiniLM-L6-v2")
        self.spell = SpellChecker()

        # =============== Dynamic Vocabulary ===============
        self.dynamic_vocab: Set[str] = set()
        self.vocab_embeddings: Dict[str, torch.Tensor] = {}
        self.vocab_frequency = defaultdict(int)

        # =============== Protected Terms ===============
        self.protected_words_by_category: Dict[str, List[str]] = {}
        self.protected_words: Set[str] = set()

        # =============== Domain Embeddings ===============
        self.domains: Dict[str, List[str]] = {}
        self.domain_embeddings: Dict[str, torch.Tensor] = {}

        # =============== Optional T5 Correction ===============
        self.enable_flan_t5 = enable_flan_t5
        if enable_flan_t5:
            self.correction_model, self.tokenizer = self._load_t5_model()
        else:
            self.correction_model, self.tokenizer = None, None

        # =============== Load Protected Words ===============
        if protected_path.exists():
            try:
                with open(protected_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    if isinstance(data, dict):
                        self.protected_words_by_category = data
                        for _, words in data.items():
                            self.protected_words.update(map(str.lower, words))
                    elif isinstance(data, list):
                        self.protected_words.update(map(str.lower, data))
                print(f"✅ Loaded {len(self.protected_words)} protected words.")
            except Exception as e:
                print(f"⚠️ Failed to load protected_word.json: {e}")

        # =============== Load Domain Keywords ===============
        if domain_path.exists():
            try:
                with open(domain_path, "r", encoding="utf-8") as f:
                    self.domains = json.load(f)
                    for domain, words in self.domains.items():
                        emb = self.embedding_model.encode(words, convert_to_tensor=True)
                        self.domain_embeddings[domain] = emb
                        self.dynamic_vocab.update(map(str.lower, words))
                print(f"✅ Loaded {len(self.domains)} domain groups.")
            except Exception as e:
                print(f"⚠️ Failed to load domain_keyword.json: {e}")

        # =============== Load Learned Vocab (Persistent Memory) ===============
        if learned_vocab_path.exists():
            try:
                with open(learned_vocab_path, "r", encoding="utf-8") as f:
                    learned_words = json.load(f)
                    self.dynamic_vocab.update(map(str.lower, learned_words))
                print(f"✅ Loaded {len(learned_words)} learned vocab words.")
            except Exception as e:
                print(f"⚠️ Failed to load learned_vocab.json: {e}")

        print(f"🧠 Total dynamic vocabulary size: {len(self.dynamic_vocab)}")

    # ============================================================
    # Load FLAN-T5 (optional)
    # ============================================================
    def _load_t5_model(self):
        model_name = "google/flan-t5-small"
        model = AutoModelForSeq2SeqLM.from_pretrained(model_name)
        tokenizer = AutoTokenizer.from_pretrained(model_name)
        return model, tokenizer

    # ============================================================
    # Normalization
    # ============================================================
    def normalize(self, text: str) -> str:
        # Keep digits and hyphens/underscores which are important for model names and numbers
        text = text.strip().lower()
        # Allow letters, digits, spaces, hyphens and underscores
        text = re.sub(r"[^a-z0-9\s\-_]", " ", text)
        # Collapse multiple spaces into one
        text = re.sub(r"\s+", " ", text)
        return text.strip()

    def _lock_phrases(self, text: str) -> Tuple[str, Dict[str, str]]:
        """Phrase locking is currently disabled.
        Return the original text and an empty mapping so downstream code
        does not receive placeholder tokens.
        """
        return text, {}

    def _unlock_phrases(self, text: str, mapping: Dict[str, str]) -> str:
        """Restore locked phrase tokens back to their original phrases.
        If mapping is empty this is a no-op.
        """
        if not mapping:
            return text
        for k, v in mapping.items():
            text = text.replace(k, v)
        return text

    # ============================================================
    # Domain Detection
    # ============================================================
    def detect_domain(self, query: str) -> str:
        if not self.domain_embeddings:
            return "general"
        q_emb = self.embedding_model.encode(query, convert_to_tensor=True)
        sims = {k: util.cos_sim(q_emb, emb).max().item() for k, emb in self.domain_embeddings.items()}
        return max(sims, key=sims.get)

    # ============================================================
    # Semantic Similarity
    # ============================================================
    def semantic_similarity(self, word1: str, word2: str) -> float:
        emb1 = self.embedding_model.encode(word1, convert_to_tensor=True)
        emb2 = self.vocab_embeddings.get(word2)
        if emb2 is None:
            emb2 = self.embedding_model.encode(word2, convert_to_tensor=True)
            self.vocab_embeddings[word2] = emb2
        return util.cos_sim(emb1, emb2).item()

    # ============================================================
    # Hybrid Similarity
    # ============================================================
    def hybrid_similarity(self, word1: str, word2: str) -> float:
        # Phonetic
        if JELLYFISH_AVAILABLE:
            soundex_match = 1.0 if jellyfish.soundex(word1) == jellyfish.soundex(word2) else 0.0
            meta_match = 1.0 if jellyfish.metaphone(word1) == jellyfish.metaphone(word2) else 0.0
            phonetic = (soundex_match + meta_match) / 2
        else:
            phonetic = 0.0

        # Fuzzy
        if JELLYFISH_AVAILABLE:
            lev = 1.0 - jellyfish.levenshtein_distance(word1, word2) / max(len(word1), len(word2), 1)
            jaro = jellyfish.jaro_winkler_similarity(word1, word2)
            dam = 1.0 - jellyfish.damerau_levenshtein_distance(word1, word2) / max(len(word1), len(word2), 1)
            fuzzy = 0.3 * lev + 0.4 * jaro + 0.3 * dam
        else:
            fuzzy = 0.0

        # Semantic
        sem = self.semantic_similarity(word1, word2)
        score = 0.25 * phonetic + 0.35 * fuzzy + 0.4 * sem
        return score

    # ============================================================
    # Best Candidate Selection
    # ============================================================
    def find_best_candidate(self, word: str) -> Optional[str]:
        best_score = 0.0
        best_word = None
        for candidate in self.dynamic_vocab:
            if word.lower() == candidate.lower():
                continue
            score = self.hybrid_similarity(word.lower(), candidate.lower())
            if score > best_score and score >= 0.6:
                best_score = score
                best_word = candidate
        return best_word

    # ============================================================
    # Word Correction
    # ============================================================
    def correct_word(self, word: str) -> str:
        w = word.lower()

        # Skip protected or known tech abbreviations
        if w in self.protected_words:
            return word

        if w in self.dynamic_vocab:
            self.vocab_frequency[w] += 1
            return word

        candidate = self.find_best_candidate(w)
        if candidate:
            self.vocab_frequency[candidate] += 1
            # Learn word dynamically
            if self.vocab_frequency[candidate] >= 2:
                self.dynamic_vocab.add(candidate)
            return candidate

        # Fallback to spell checker
        correction = self.spell.correction(word)
        if correction:
            self.dynamic_vocab.add(correction.lower())
        return correction or word

    # ============================================================
    # Query Correction
    # ============================================================
    def correct_query(self, query: str) -> str:
        try:
            # Lock phrases that must survive token-level corrections
            locked, mapping = self._lock_phrases(query)

            normalized = self.normalize(locked)
            words = normalized.split()
            corrected_words = [self.correct_word(w) for w in words]
            hybrid_corrected = " ".join(corrected_words)
            domain = self.detect_domain(hybrid_corrected)
            llm_result = self.llm_correct(hybrid_corrected, domain)

            final = llm_result or hybrid_corrected
            # restore locked phrases (underscores preserved)
            final = self._unlock_phrases(final, mapping)
            # replace multiple underscores/spaces if any
            final = re.sub(r"_+", "_", final)
            final = final.replace('_', ' ')

            return final
        except Exception as e:
            # Defensive: if anything fails in correction, log and return original lowercased normalized query
            try:
                print(f"[QUERY_CORRECTOR_ERROR] Exception during correct_query: {e}")
            except Exception:
                pass
            # fallback: best-effort normalization
            try:
                return self.normalize(query)
            except Exception:
                return query

    # ============================================================
    # LLM Correction (Optional)
    # ============================================================
    def llm_correct(self, query: str, domain: str) -> Optional[str]:
        if not self.correction_model:
            return None
        prompt = f"Correct typos in this {domain} query: {query}\nCorrected:"
        inputs = self.tokenizer(prompt, return_tensors="pt", truncation=True, max_length=512)
        outputs = self.correction_model.generate(**inputs, max_length=128, num_beams=4)
        corrected = self.tokenizer.decode(outputs[0], skip_special_tokens=True).strip()
        return corrected if corrected.lower() != query.lower() else None

    # ============================================================
    # Save Learned Vocabulary
    # ============================================================
    def save_learned_vocab(self, path="data/learned_vocab.json"):
        try:
            with open(path, "w", encoding="utf-8") as f:
                json.dump(list(self.dynamic_vocab), f, indent=2)
            print(f"💾 Saved {len(self.dynamic_vocab)} learned words.")
        except Exception as e:
            print(f"⚠️ Failed to save learned vocab: {e}")


# ============================================================
# TEST
# ============================================================
if __name__ == "__main__":
    print("\n" + "=" * 70)
    print("🧪 TESTING UNIVERSAL DYNAMIC QUERY CORRECTOR")
    print("=" * 70 + "\n")

    corrector = DynamicQueryCorrector(enable_flan_t5=False)

    test_queries = [
        "pyton develper jobs in san francisco",
        "senoir javascrip enginer with high salry",
        "price of iphon 15 pro max",
        "wether forcast for tommorow",
        "get latest nws about artifical inteligence",
    ]

    for query in test_queries:
        print("=" * 70)
        print(f"🔍 Original: {query}")
        corrected = corrector.correct_query(query)
        domain = corrector.detect_domain(corrected)
        print(f"✅ Corrected: {corrected}")
        print(f"🌐 Domain: {domain}")
        print("=" * 70 + "\n")

    # Save new words
    corrector.save_learned_vocab()
