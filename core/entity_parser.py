
import re
import json
from pathlib import Path
from typing import List, Dict, Set, Tuple, Any, Optional
from datetime import datetime, timedelta
from collections import defaultdict, Counter
import warnings

import spacy
from spacy.matcher import Matcher, PhraseMatcher
from spacy.tokens import Doc, Span, Token
from sentence_transformers import SentenceTransformer, util

try:
    import dateparser
except ImportError:
    dateparser = None




class MetadataNormalizer:
    """
    Normalizes metadata fields using:
    1️⃣ Semantic similarity via SentenceTransformer model
    2️⃣ Fallback to backup JSON synonyms if model fails
    """

    def __init__(self, backup_json_path: Optional[Path] = None, model_name: str = "all-MiniLM-L6-v2"):
        self.model = SentenceTransformer(model_name)
        self.canonical_fields = set()  # All canonical fields from JSON
        self.backup_json = {}

        # Load backup JSON if provided
        if backup_json_path and backup_json_path.exists():
            with open(backup_json_path, "r", encoding="utf-8") as f:
                loaded_json = json.load(f)

            # Flatten JSON to map synonym → canonical
            flattened = {}
            for domain, fields in loaded_json.items():
                for canonical, synonyms in fields.items():
                    self.canonical_fields.add(canonical.lower())
                    for syn in synonyms:
                        flattened[syn.lower()] = canonical.lower()

            self.backup_json = flattened

        # Precompute embeddings for canonical fields
        if self.canonical_fields:
            self.canonical_embeddings = self.model.encode(list(self.canonical_fields), convert_to_tensor=True)
        else:
            self.canonical_embeddings = None

    def model_predict(self, field: str) -> Optional[str]:
        """Predict canonical field using semantic similarity model."""
        if self.canonical_embeddings is None:
            return None

        query_emb = self.model.encode(field, convert_to_tensor=True)
        similarities = util.cos_sim(query_emb, self.canonical_embeddings)
        top_idx = similarities.argmax().item()
        max_score = similarities[0][top_idx].item()

        # Confidence threshold (tune as needed)
        if max_score >= 0.65:
            return list(self.canonical_fields)[top_idx]
        return None

    def normalize(self, metadata_list: List[str]) -> List[str]:
        normalized = []

        for field in metadata_list:
            field_lower = field.lower().replace(" ", "_")

            # Step 1: Try model prediction
            canonical = self.model_predict(field_lower)

            # Step 2: Fallback to backup JSON if model fails
            if canonical is None and self.backup_json:
                canonical = self.backup_json.get(field_lower, field_lower)

            normalized.append(canonical)

        # Remove duplicates while preserving order
        seen = set()
        unique = []
        for x in normalized:
            if x not in seen:
                seen.add(x)
                unique.append(x)

        return unique


class EntityParser:
    
    
    def __init__(self):
        """
        Initialize the Entity Parser with all required components.
        """
        # === FILE PATHS ===
        self.data_dir = Path(__file__).parent / "data"
        
        # === SPACY NLP MODEL ===
        self.spacy_model = "en_core_web_sm"
        try:
            self.nlp = spacy.load(self.spacy_model)
            print(f"✅ Loaded spaCy model: {self.spacy_model}")
        except OSError:
            print(f"❌ spaCy model '{self.spacy_model}' not found!")
            print("   Run: python -m spacy download en_core_web_sm")
            raise

        self.protected_words: Set[str] = set()
        self.domain_keywords: Dict[str, List[str]] = {}
        self.metadata_fields: Dict[str, List[str]] = {}
        backup_json_path = self.data_dir / "metadata_synonyms.json"
        self.metadata_normalizer = MetadataNormalizer(backup_json_path)



        # Load data files
        self.load_domain_keywords()
        self.load_metadata_keywords()
        self.load_protected_words()
        
        # Initialize matchers
        self.matcher = Matcher(self.nlp.vocab)
        self.phrase_matcher = PhraseMatcher(self.nlp.vocab, attr="LOWER")
        
        # Initialize semantic model for intelligent segmentation
        print("🔄 Loading semantic model for intelligent segmentation...")
        self.semantic_model = SentenceTransformer('all-MiniLM-L6-v2')
        
        # Precompute domain embeddings for faster segmentation
        #self.domain_embeddings = self._precompute_domain_embeddings()
        
        print(f"✅ EntityParser initialized successfully")
    

    def load_domain_keywords(self) -> None:
        """Load domain-specific keywords."""
        try:
            domain_file = self.data_dir / "domain_keyword.json"
            with open(domain_file, "r", encoding="utf-8") as f:
                self.domain_keywords = json.load(f)
            print(f"✅ Loaded {len(self.domain_keywords)} domain keyword sets")
        except Exception as e:
            print(f"⚠️ Could not load domain keywords: {e}")
            self.domain_keywords = {}
        

    def load_metadata_keywords(self) -> None:
        """Load metadata field keywords."""
        try:
            metadata_file = self.data_dir / "metadata_keyword.json"
            with open(metadata_file, "r", encoding="utf-8") as f:
                self.metadata_fields = json.load(f)
            print(f"✅ Loaded {len(self.metadata_fields)} metadata field sets")
        except Exception as e:
            print(f"⚠️ Could not load metadata keywords: {e}")
            self.metadata_fields = {}

    def load_protected_words(self) -> None:
        """Load protected words that should never be split."""
        try:
            protected_file = self.data_dir / "protected_word.json"
            with open(protected_file, "r", encoding="utf-8") as f:
                data = json.load(f)
                # Flatten all categories into a single set
                for category_words in data.values():
                    self.protected_words.update(word.lower() for word in category_words)
            print(f"✅ Loaded {len(self.protected_words)} protected words")
        except Exception as e:
            print(f"⚠️ Could not load protected words: {e}")
            self.protected_words = set()

    def calculate_domain_scores(self, text: str) -> Dict[str, float]:
        """
        Calculate domain relevance scores with protected word boosting.
        Protected words provide initial domain hints even without keyword matches.
        
        Args:
            text: Text segment to analyze
            
        Returns:
            Dictionary of domain scores
        """
        text_lower = text.lower()
        text_words = set(re.findall(r'\b\w+\b', text_lower))
        
        # Check for protected words (high signal strength)
        protected_matches = text_words.intersection(self.protected_words)
        
        scores = {}
        for domain, keywords in self.domain_keywords.items():
            keyword_set = {kw.lower() for kw in keywords}
            matches = text_words.intersection(keyword_set)
            
            # Calculate base score from keyword matches
            if matches:
                coverage = len(matches) / max(len(text_words), 1)
                importance = len(matches) / max(len(keyword_set), 1)
                base_score = (coverage * 0.5) + (importance * 0.5)
            else:
                base_score = 0.0
            
            # Boost score based on protected word context
            boost = 0.0
            if protected_matches:
                # Tech terms + job keywords → job_search
                tech_terms = {'python', 'java', 'javascript', 'react', 'nodejs', 'docker', 'aws', 'azure'}
                if domain == 'job_search' and any(pw in tech_terms for pw in protected_matches):
                    boost = 0.25
                
                # Product brands → price_search
                brands = {'iphone', 'samsung', 'macbook', 'laptop', 'dell', 'hp', 'lenovo'}
                if domain == 'price_search' and any(pw in brands for pw in protected_matches):
                    boost = 0.25
                
                # Locations can boost multiple domains slightly
                cities = {'lahore', 'karachi', 'islamabad', 'new york', 'london', 'tokyo'}
                if any(pw in cities for pw in protected_matches):
                    if domain in ['job_search', 'weather_check', 'time_query']:
                        boost = max(boost, 0.10)  # Don't override stronger boosts
            
            # Even without keyword matches, protected words can establish domain
            # This ensures "python jobs" gets assigned to job_search
            if base_score == 0.0 and boost > 0:
                scores[domain] = boost
            else:
                scores[domain] = min(1.0, base_score + boost)
        
        return scores

    def detect_metadata_in_segment(self, segment: str, domain: str) -> List[str]:
        """
        Detect which metadata fields are referenced in a segment.
        
        Args:
            segment: Text segment
            domain: Domain to check against
            
        Returns:
            List of metadata field names found
        """
        if domain not in self.metadata_fields:
            return []
        
        segment_lower = segment.lower()
        segment_words = set(re.findall(r'\b\w+\b', segment_lower))
        
        found_metadata = []
        for field in self.metadata_fields[domain]:
            field_lower = field.lower()
            field_words = set(field_lower.replace('_', ' ').split())
         

            
            # Check if field name or its components appear
            if field_lower in segment_lower or any(fw in segment_words for fw in field_words):
                found_metadata.append(field)
        doc = self.nlp(segment)
        if any(ent.label_ in ['GPE', 'LOC'] for ent in doc.ents):
            if 'location' not in found_metadata:
                found_metadata.append('location')

    # 3️⃣ Detect 'location' after prepositions 'in' or 'within'
        preposition_pattern = re.compile(
        r'\b(?:in|within)\s+([A-Z][a-zA-Z]+(?:\s+[A-Z][a-zA-Z]+)*)',
        re.IGNORECASE
            )  

        matches = preposition_pattern.findall(segment)
        if matches:
            if 'location' not in found_metadata:
                found_metadata.append('location')

        return list(set(found_metadata))
        
        

    def extract_entities_from_segment(self, segment: str) -> Dict[str, List[str]]:
        """
        Extract named entities from a text segment.
        
        Args:
            segment: Text segment
            
        Returns:
            Dictionary of entity types and their values
        """
        doc = self.nlp(segment)
        
        entities = {
            'locations': [],
            'organizations': [],
            'persons': [],
            'products': [],
            'money': [],
            'dates': [],
            'numbers': []
        }
        
        for ent in doc.ents:
            if ent.label_ in ['GPE', 'LOC']:
                entities['locations'].append(ent.text)
            elif ent.label_ == 'ORG':
                entities['organizations'].append(ent.text)
            elif ent.label_ == 'PERSON':
                entities['persons'].append(ent.text)
            elif ent.label_ == 'PRODUCT':
                entities['products'].append(ent.text)
            elif ent.label_ == 'MONEY':
                entities['money'].append(ent.text)
            elif ent.label_ == 'DATE':
                entities['dates'].append(ent.text)
        
        # Extract numbers
        for token in doc:
            if token.pos_ == 'NUM' or token.like_num:
                entities['numbers'].append(token.text)
        
        return entities

    def split_query_semantically(self, query: str) -> List[str]:
        """
        Split query into segments using semantic analysis with sentence transformers.
        Falls back to delimiter-based splitting for simple queries.
        
        Args:
            query: Full query string
            
        Returns:
            List of semantically coherent query segments
        """
        # First, try delimiter-based splitting as candidate boundaries
        delimiter_segments = self._split_by_delimiters(query)
        
        # If only one segment, try semantic splitting
        if len(delimiter_segments) == 1:
            return self._semantic_boundary_detection(query)
        
        # For multiple delimiter segments, validate with semantic coherence
        validated_segments = self._validate_segments_semantically(delimiter_segments)
        
        return validated_segments
    
    def _split_by_delimiters(self, query: str) -> List[str]:
        """
        Split query by common delimiters (helper method).
        
        Args:
            query: Full query string
            
        Returns:
            List of delimiter-split segments
        """
        # First split on punctuation only (commas/semicolons) — keep conjunction handling
        # conditional so we don't blindly split phrases like "price of fan" or
        # metadata tokens joined by 'and' that should remain together.
        segments = re.split(r'[,;]', query)
        segments = [seg.strip() for seg in segments if seg.strip()]

        # Now further split on 'and' / 'also' only when they appear to separate
        # two meaningful clauses. Heuristic: split when both sides look "meaningful":
        # - contain 2+ words OR
        # - contain a number OR
        # - contain a metadata keyword or domain keyword (so "links and salary" splits)

        conj_re = re.compile(r'\b(?:and|also)\b', flags=re.IGNORECASE)
        final_segments: List[str] = []

        # helper to decide if a fragment is meaningful
        def is_meaningful_fragment(text: str) -> bool:
            if not text or not text.strip():
                return False
            toks = re.findall(r"\w+", text)
            if len(toks) >= 2:
                return True
            # contains numeric token
            if re.search(r"\d+", text):
                return True
            # metadata keywords
            low = text.lower()
            try:
                for field_list in self.metadata_fields.values():
                    for kw in field_list:
                        if kw.lower() in low:
                            return True
            except Exception:
                pass
            # domain keywords
            try:
                for _, kws in self.domain_keywords.items():
                    for kw in kws:
                        if kw.lower() in low:
                            return True
            except Exception:
                pass
            return False

        for seg in segments:
            if not conj_re.search(seg):
                final_segments.append(seg)
                continue

            # tentative parts split on conjunctions
            parts = [p.strip() for p in conj_re.split(seg) if p.strip()]
            if len(parts) <= 1:
                final_segments.append(seg)
                continue

            # decide merges: we will keep a part separate only when both sides
            # of a conjunction are meaningful — otherwise re-join
            merged: List[str] = []
            i = 0
            while i < len(parts):
                cur = parts[i]
                if i + 1 < len(parts):
                    left = cur
                    right = parts[i + 1]
                    if is_meaningful_fragment(left) and is_meaningful_fragment(right):
                        merged.append(left)
                        i += 1
                    else:
                        # re-attach with 'and' to preserve phrase
                        merged.append(f"{left} and {right}")
                        i += 2
                else:
                    merged.append(cur)
                    i += 1

            final_segments.extend([m for m in merged if m])

        # final cleanup
        final_segments = [s.strip() for s in final_segments if s.strip()]
        return final_segments
    
    def _semantic_boundary_detection(self, query: str) -> List[str]:
        """
        Detect semantic boundaries using phrase-based domain assignment.
        Uses a sliding window approach to preserve context and avoid token loss.
        
        Args:
            query: Query string without delimiters
            
        Returns:
            List of semantically split segments
        """
        doc = self.nlp(query)
        
        # Filter meaningful tokens (skip punctuation)
        tokens = [t for t in doc if not t.is_punct and not t.is_space]
        
        if len(tokens) == 0:
            return [query]
        
        # Step 1: Assign domain scores to each token using forward context window
        token_data = []
        
        for i, token in enumerate(tokens):
            # Use forward-looking window: current + next 2 tokens
            window_end = min(len(tokens), i + 3)
            window_tokens = tokens[i:window_end]
            window_text = ' '.join([t.text for t in window_tokens])
            
            # Calculate domain scores
            domain_scores = self.calculate_domain_scores(window_text)
            
            if domain_scores and max(domain_scores.values()) > 0:
                top_domain = max(domain_scores.items(), key=lambda x: x[1])
                assigned_domain = top_domain[0]
                confidence = top_domain[1]
            else:
                assigned_domain = 'other'
                confidence = 0.0
            
            token_data.append({
                'token': token,
                'text': token.text,
                'domain': assigned_domain,
                'confidence': confidence,
                'pos': token.pos_,
                'is_stop': token.is_stop
            })
        
        # Step 2: Group consecutive tokens with same domain into segments
        # Similar to your phrase grouping logic
        segments = []
        current_group = [token_data[0]]
        current_domain = token_data[0]['domain']
        
        for i in range(1, len(token_data)):
            td = token_data[i]
            
            # Check if domain changed
            if td['domain'] != current_domain:
                # Domain boundary - finalize current segment
                segment_text = ' '.join([item['text'] for item in current_group])
                segments.append(segment_text)
                
                # Start new segment
                current_group = [td]
                current_domain = td['domain']
            else:
                # Same domain - add to current group
                current_group.append(td)
        
        # Add final segment
        if current_group:
            segment_text = ' '.join([item['text'] for item in current_group])
            segments.append(segment_text)
        
        # Step 3: Post-process to merge very short segments (single stopwords)
        merged = self._merge_orphaned_tokens(segments, token_data)
        
        # Return segments only if we have multiple meaningful ones
        return merged if len(merged) > 1 else [query]
    
    def _merge_orphaned_tokens(self, segments: List[str], token_data: List[Dict]) -> List[str]:
        """
        Merge single-word segments (especially stopwords/prepositions) with adjacent segments.
        Similar to your phrase grouping strategy.
        
        Args:
            segments: Raw segments
            token_data: Token metadata
            
        Returns:
            Cleaned segments
        """
        if len(segments) <= 1:
            return segments
        
        merged = []
        i = 0
        
        while i < len(segments):
            seg = segments[i]
            words = seg.split()
            
            # If segment is just 1 word and it's a stopword/preposition
            if len(words) == 1:
                word_lower = words[0].lower()
                # Check if it's a weak signal (preposition, article, etc.)
                is_weak = word_lower in {'in', 'at', 'of', 'the', 'a', 'an', 'with', 'for', 'and', 'or'}
                
                if is_weak and i < len(segments) - 1:
                    # Merge with next segment
                    merged.append(seg + ' ' + segments[i + 1])
                    i += 2
                elif i > 0 and merged:
                    # Merge with previous segment
                    merged[-1] = merged[-1] + ' ' + seg
                    i += 1
                else:
                    # Keep as-is
                    merged.append(seg)
                    i += 1
            else:
                # Multi-word segment - keep it
                merged.append(seg)
                i += 1
        
        return merged
    
    def _reconstruct_segment(self, phrase_data_list: List[Dict], original_query: str) -> str:
        """
        Reconstruct segment text from phrase data, preserving original query structure.
        
        Args:
            phrase_data_list: List of phrase dictionaries
            original_query: Original query string
            
        Returns:
            Reconstructed segment text
        """
        if not phrase_data_list:
            return ""
        
        # Get start and end positions
        start_idx = phrase_data_list[0]['phrase']['start']
        end_idx = phrase_data_list[-1]['phrase']['end']
        
        # Extract from original query using character positions
        doc = self.nlp(original_query)
        
        if start_idx < len(doc) and end_idx <= len(doc):
            start_char = doc[start_idx].idx
            end_char = doc[end_idx - 1].idx + len(doc[end_idx - 1].text)
            return original_query[start_char:end_char]
        
        # Fallback: concatenate phrase texts
        return ' '.join([pd['phrase']['text'] for pd in phrase_data_list])
    
    def _validate_segments_semantically(self, segments: List[str]) -> List[str]:
        """
        Validate delimiter-split segments - NO merging, just domain assignment.
        Each delimiter-separated part is treated as independent.
        
        Args:
            segments: List of delimiter-split segments
            
        Returns:
            List of validated segments (unchanged from input)
        """
        # For delimiter-based splits, trust the delimiters and don't merge
        # The user explicitly used commas/semicolons/"and" to separate intents
        return segments

    def segment_query_by_domain(self, query: str) -> Dict[str, Any]:
        """
        Main method: Segment query by domain and extract metadata for each segment.
        Uses semantic analysis for intelligent segmentation.
        
        Args:
            query: Complete user query (can contain multiple domains)
            
        Returns:
            Dictionary with domain segments, their metadata, and entities
        """
        # Split query into segments using semantic analysis
        segments = self.split_query_semantically(query)

        # Optional debug output to help trace segmentation issues
        try:
            import os
            if os.getenv('DEBUG_PARSER', '0') == '1':
                print("[DEBUG_PARSER] query:", query)
                print("[DEBUG_PARSER] raw segments:")
                for i, s in enumerate(segments):
                    print(f"  {i+1}: '{s}'")
        except Exception:
            pass
        
        results = {
            'original_query': query,
            'segments': [],
            'domain_count': 0,
            'metadata_summary': {},
            'segmentation_method': 'semantic'  # Track which method was used
        }
        
        for segment in segments:
            # Calculate domain scores for this segment
            domain_scores = self.calculate_domain_scores(segment)
            
            # Get primary domain (highest score)
            if domain_scores:
                primary_domain = max(domain_scores.items(), key=lambda x: x[1])
                domain_name, confidence = primary_domain
                
                # IMPORTANT: Keep ALL segments, even with low confidence
                # Don't filter based on confidence threshold - every segment matters!
                
                # Detect metadata in this segment
                metadata = self.detect_metadata_in_segment(segment, domain_name)
                
                # Extract entities
                entities = self.extract_entities_from_segment(segment)
                
                # Build segment result
                segment_data = {
                    'text': segment,
                    'domain': domain_name,
                    'confidence': round(confidence, 3),
                    'metadata_fields': metadata,
                    'entities': {k: v for k, v in entities.items() if v},
                    'all_domain_scores': {k: round(v, 3) for k, v in domain_scores.items() if v > 0}
                }
                
                results['segments'].append(segment_data)
                results['domain_count'] += 1
                
                # Update metadata summary
                if domain_name not in results['metadata_summary']:
                    results['metadata_summary'][domain_name] = set()
                results['metadata_summary'][domain_name].update(metadata)
        
        # Convert sets to lists for JSON serialization
        # Normalize metadata and remove duplicates
        normalized_summary = {}
        for domain, fields in results['metadata_summary'].items():
            normalized_summary[domain] = self.metadata_normalizer.normalize(fields)

        results['metadata_summary'] = normalized_summary

# Normalize each segment's metadata too
        for seg in results['segments']:
            seg['metadata_fields'] = self.metadata_normalizer.normalize(seg['metadata_fields'])

        
        
        return results

    def extract_domain_specific_parts(self, query: str) -> Dict[str, Dict[str, Any]]:
        """
        Extract domain-specific parts with their metadata (simplified output).
        
        Args:
            query: Complete user query
            
        Returns:
            Dictionary keyed by domain, each containing segment, metadata, and entities
        """
        segmentation = self.segment_query_by_domain(query)
        
        result = {}
        for segment_data in segmentation['segments']:
            domain = segment_data['domain']
            
            if domain not in result:
                result[domain] = {
                    'segments': [],
                    'metadata': set(),
                    'entities': defaultdict(list)
                }
            
            result[domain]['segments'].append(segment_data['text'])
            result[domain]['metadata'].update(segment_data['metadata_fields'])
            
            for ent_type, ent_values in segment_data['entities'].items():
                result[domain]['entities'][ent_type].extend(ent_values)
        
        # Convert to final format
        final_result = {}
        for domain, data in result.items():
            final_result[domain] = {
                'segment': ', '.join(data['segments']),
                'metadata': list(data['metadata']),
                'entities': {k: list(set(v)) for k, v in data['entities'].items() if v}
            }
        
        return final_result


# === TEST RUN ===
if __name__ == "__main__":
    print("\n" + "=" * 70)
    print("🧩 SEMANTIC QUERY SEGMENTATION TEST")
    print("=" * 70 + "\n")
    
    parser = EntityParser()
    
    test_queries = [
        "give me jobs in lahore for python engineer with links, headers and price of iphone13 ,weather in lahore",  # No commas!
        "show me job_title and salary for software developer and the price of macbook",
        "news about AI and time in new york",
        "find senior engineer position with salary_range in karachi and weather forecast",
        "python jobs in karachi iphone 13 price latest news"  # Mixed domains, no delimiters
    ]
    
    print("📋 Testing Semantic vs Delimiter-based Segmentation:\n")
    
    for query in test_queries:
        print(f"{'='*70}")
        print(f"Query: {query}")
        print(f"{'='*70}\n")
        
        # Show delimiter-based (old method)
        delimiter_segs = parser._split_by_delimiters(query)
        print(f"🔸 Delimiter-based: {len(delimiter_segs)} segments")
        for i, seg in enumerate(delimiter_segs, 1):
            print(f"   {i}. '{seg}'")
        
        # Show semantic (new method)
        semantic_segs = parser.split_query_semantically(query)
        print(f"\n🔹 Semantic-based: {len(semantic_segs)} segments")
        for i, seg in enumerate(semantic_segs, 1):
            domain_scores = parser.calculate_domain_scores(seg)
            top_domain = max(domain_scores.items(), key=lambda x: x[1]) if domain_scores else ('unknown', 0)
            print(f"   {i}. '{seg}' → {top_domain[0]} ({top_domain[1]:.2f})")
        
        print("\n" + "-" * 70 + "\n")
    
    print("\n" + "=" * 70)
    print("📊 FULL DOMAIN SEGMENTATION TEST")
    print("=" * 70 + "\n")
    
    # Test full segmentation
    test_query = "python jobs in lahore with salary information,links,urls,titles,company name,headers in london and price of macbook pro and weather forecast in lahore"
    
    print(f"Query: {test_query}\n")
    
    # DEBUG: Show raw semantic segments first
    print("🔍 DEBUG: Raw semantic segments:")
    raw_segments = parser.split_query_semantically(test_query)
    for i, seg in enumerate(raw_segments, 1):
        domain_scores = parser.calculate_domain_scores(seg)
        top_domain = max(domain_scores.items(), key=lambda x: x[1]) if domain_scores else ('unknown', 0)
        print(f"   {i}. '{seg}' → {top_domain[0]} (confidence: {top_domain[1]:.3f})")
    print()
    
    result = parser.segment_query_by_domain(test_query)
    
    print(f"📌 Segmentation Method: {result['segmentation_method']}")
    print(f"📌 Total Segments: {len(result['segments'])}")
    print(f"📌 Domains Found: {result['domain_count']}\n")
    
    for i, seg in enumerate(result['segments'], 1):
        print(f"Segment {i}:")
        print(f"   Text: '{seg['text']}'")
        print(f"   Domain: {seg['domain']} (confidence: {seg['confidence']})")
        print(f"   Metadata: {seg['metadata_fields']}")
        if seg['entities']:
            print(f"   Entities: {seg['entities']}")
        print()
    
    print("🎯 Domain-Specific Parts:")
    domain_parts = parser.extract_domain_specific_parts(test_query)
    print(json.dumps(domain_parts, indent=2))
    
    print("\n" + "=" * 70 + "\n")