"""
Natural-language inference in batches: the cached NLI call with its pre-filter, and
collection of the forward and reverse pairs scored for each criterion in one batch.

Part of GradingEngine (see engine.py); methods are called through cls.
"""
import re
from typing import List, Dict, Any, Tuple, Optional, Set

import numpy as np
from sklearn.metrics.pairwise import cosine_similarity

from backend.app.services.models_loader import ModelsLoader


class NLIBatchMixin:
    @classmethod
    def _predict_nli_batch(
        cls,
        pairs: List[Tuple[str, str]],
        known_table_headers: Optional[Set[str]] = None,
        batch_size: int = 32
    ) -> List[Dict[str, float]]:
        """
        Batched and memoized NLI inference with pre-NLI structural and zero-overlap filtering:
        1. Checks in-memory NLI cache.
        2. Applies structural table-vs-prose isolation (mismatched c_subj/prop_subj).
        3. Applies zero content-token overlap + cosine similarity < 0.12 guard.
        4. Runs bounded batch DeBERTa NLI inference (batch_size=32) for remaining uncached pairs
           under torch.inference_mode().
        """
        if not pairs:
            return []

        # Collected locally so a bounded-cache eviction can never drop a result mid-call
        results: Dict[Tuple[str, str], Dict[str, float]] = {}
        no_overlap: List[Tuple[str, str]] = []
        for p, h in dict.fromkeys(pairs):
            cached = ModelsLoader._nli_cache.get((p, h))
            if cached is not None:
                results[(p, h)] = cached
                continue
            if not (cls._extract_content_tokens(p) & cls._extract_content_tokens(h)):
                no_overlap.append((p, h))

        # Zero content-token overlap + cosine similarity < 0.12 guard. All the texts are
        # embedded in one call instead of two single-text calls per pair.
        if no_overlap:
            texts = list(dict.fromkeys(t for pair in no_overlap for t in pair))
            emb_by_text = dict(zip(texts, ModelsLoader.encode_texts(texts)))
            for p, h in no_overlap:
                sim = float(cosine_similarity([emb_by_text[p]], [emb_by_text[h]])[0][0])
                if sim < 0.12:
                    neutral = {
                        "contradiction": 0.0,
                        "entailment": 0.0,
                        "neutral": 1.0
                    }
                    # Kept out of the shared NLI cache: it is a filter decision, not a model
                    # score, and a direct ModelsLoader.predict_nli call must get the real one
                    results[(p, h)] = neutral

        uncached = [p for p in dict.fromkeys(pairs) if p not in results]
        if uncached:
            for pair, res in zip(uncached, ModelsLoader.predict_nli_batch(uncached, batch_size=batch_size)):
                results[pair] = res

        return [results[p] for p in pairs]

    @classmethod
    def _collect_forward_nli_pairs(
        cls,
        *,
        target_propositions: List[str],
        target_prop_embs: Optional[np.ndarray],
        model_propositions: List[str],
        model_prop_emb_map: Dict[str, np.ndarray],
        candidate_windows: List[str],
        cand_embs: np.ndarray,
        student_sentences: List[str],
        num_sentences: int,
        student_tokens: Set[str],
        q_tokens: Set[str],
        isolation_texts: List[str],
        isolation_embs: Optional[np.ndarray],
        known_table_headers: Set[str],
        criterion_name: str,
        criterion_description: str,
        all_criteria_descriptions: Optional[Dict[str, str]],
    ) -> Tuple[List[Dict[str, Any]], List[Tuple[str, str]]]:
        """
        For each target proposition: its best-matching answer spans, aligned model-answer
        propositions, the sentences worth checking for contradiction, and so on (one
        "meta" dict per proposition, in order). Also returns every forward
        (answer span, proposition) pair to score with NLI, so that is one batch call.
        """
        fwd_pairs_to_batch: List[Tuple[str, str]] = []
        prop_precomputed: List[Dict[str, Any]] = []

        for prop_idx, prop in enumerate(target_propositions):
            prop_subj = cls._extract_linearized_subject(prop, known_table_headers)
            prop_emb = target_prop_embs[prop_idx] if target_prop_embs is not None else ModelsLoader.encode_texts([prop])[0]
            sims = cosine_similarity([prop_emb], cand_embs)[0]
            best_idx = int(sims.argmax())
            best_sim = float(sims[best_idx])
            best_cand = candidate_windows[best_idx]

            # Intra-Criterion sibling propositions
            sibling_prop_indices = [j for j in range(len(target_propositions)) if j != prop_idx]
            sibling_prop_embs = target_prop_embs[sibling_prop_indices] if (target_prop_embs is not None and sibling_prop_indices) else None
            sibling_props = [target_propositions[j] for j in sibling_prop_indices]

            if isolation_embs is not None and len(isolation_texts) > 0:
                active_indices = [idx for idx, t in enumerate(isolation_texts) if t != prop]
                prop_other_embs = isolation_embs[active_indices] if active_indices else None
            else:
                prop_other_embs = None

            prop_tokens = cls._extract_content_tokens(prop)
            distinctive_prop_tokens = prop_tokens - q_tokens

            # Grounding against teacher's model answer
            aligned_model_props = []
            dist_prop_toks = prop_tokens - q_tokens
            for mp in model_propositions:
                # Structural table-vs-prose isolation check between prop and model proposition
                mp_subj = cls._extract_linearized_subject(mp, known_table_headers)
                if prop_subj is not None and mp_subj is not None:
                    if prop_subj[1].lower() != mp_subj[1].lower():
                        continue
                elif prop_subj is not None and mp_subj is None:
                    if prop_subj[1].lower() not in mp.lower():
                        continue
                elif prop_subj is None and mp_subj is not None:
                    if mp_subj[1].lower() not in prop.lower():
                        continue

                mp_emb = model_prop_emb_map.get(mp) if mp in model_prop_emb_map else ModelsLoader.encode_texts([mp])[0]
                mp_sim = float(cosine_similarity([prop_emb], [mp_emb])[0][0])
                mp_tokens = cls._extract_content_tokens(mp)
                if mp_sim >= 0.50 or (mp_sim >= 0.35 and bool(dist_prop_toks & mp_tokens)):
                    aligned_model_props.append((mp, mp_sim, mp_tokens))

            if aligned_model_props:
                aligned_model_props = sorted(aligned_model_props, key=lambda x: x[1], reverse=True)[:10]

            if aligned_model_props:
                aux_model_tokens = set().union(*(tokens for _, _, tokens in aligned_model_props)) - q_tokens
                augmented_distinctive_tokens = distinctive_prop_tokens | aux_model_tokens
            else:
                augmented_distinctive_tokens = distinctive_prop_tokens

            distinctive_overlap = augmented_distinctive_tokens & student_tokens
            distinctive_ratio = len(distinctive_overlap) / len(augmented_distinctive_tokens) if augmented_distinctive_tokens else 1.0

            # Candidate indices for prop: include top matching windows plus adjacent 2-sentence sliding windows
            candidate_indices = []
            for i, cand_w in enumerate(candidate_windows):
                if i == best_idx or sims[i] >= 0.25 or cls._is_conceptually_related(cand_w, prop, float(sims[i]), augmented_distinctive_tokens, prop_tokens):
                    candidate_indices.append(i)
            candidate_indices = sorted(candidate_indices, key=lambda idx: sims[idx], reverse=True)[:14]
            if best_idx not in candidate_indices and best_idx < len(candidate_windows):
                candidate_indices.insert(0, best_idx)

            # Ensure adjacent 2-sentence sliding windows (sent[i] + sent[i+1]) always run during forward entailment
            adj_start = num_sentences
            adj_end = min(len(candidate_windows), num_sentences + max(0, num_sentences - 1))
            adj_indices = sorted(range(adj_start, adj_end), key=lambda idx: sims[idx], reverse=True)[:5]
            for adj_i in adj_indices:
                if adj_i not in candidate_indices:
                    candidate_indices.append(adj_i)

            for i in candidate_indices:
                fwd_pairs_to_batch.append((candidate_windows[i], prop))

            # Non-adjacent Top-2 Sentence Synthesis for multi-paragraph prose/entity coverage
            synth_cand: Optional[str] = None
            synth_sim: float = 0.0
            if num_sentences >= 3:
                eligible_s_indices = []
                for s_i in range(num_sentences):
                    s_sim_val = float(sims[s_i])
                    if s_sim_val < 0.30:
                        continue
                    if prop_subj is not None:
                        s_subj_i = cls._extract_linearized_subject(student_sentences[s_i], known_table_headers)
                        if s_subj_i is not None and s_subj_i[1].strip().lower() != prop_subj[1].strip().lower():
                            continue
                    eligible_s_indices.append((s_i, s_sim_val))
                eligible_s_indices.sort(key=lambda x: x[1], reverse=True)
                if len(eligible_s_indices) >= 2:
                    idx1 = eligible_s_indices[0][0]
                    idx2 = next((idx for idx, _ in eligible_s_indices[1:] if abs(idx - idx1) > 1), None)
                    if idx2 is not None:
                        lo, hi = min(idx1, idx2), max(idx1, idx2)
                        synth_cand = f"{student_sentences[lo]} {student_sentences[hi]}"
                        synth_emb = ModelsLoader.encode_texts([synth_cand])[0]
                        synth_sim = float(cosine_similarity([prop_emb], [synth_emb])[0][0])
                        fwd_pairs_to_batch.append((synth_cand, prop))

            # Model props candidate indices
            mp_indices_dict = {}
            if aligned_model_props:
                for mp, _, _ in aligned_model_props:
                    mp_emb = model_prop_emb_map.get(mp) if mp in model_prop_emb_map else ModelsLoader.encode_texts([mp])[0]
                    mp_sims = cosine_similarity([mp_emb], cand_embs)[0]
                    mp_best_idx = int(mp_sims.argmax())
                    mp_indices = [
                        i for i in range(len(candidate_windows))
                        if i == mp_best_idx or mp_sims[i] >= 0.25
                    ]
                    mp_indices = sorted(mp_indices, key=lambda idx: mp_sims[idx], reverse=True)[:10]
                    if mp_best_idx not in mp_indices and mp_best_idx < len(candidate_windows):
                        mp_indices.insert(0, mp_best_idx)
                    mp_indices_dict[mp] = mp_indices
                    for i in mp_indices:
                        fwd_pairs_to_batch.append((candidate_windows[i], mp))
                        fwd_pairs_to_batch.append((candidate_windows[i], prop))
                    if synth_cand is not None:
                        fwd_pairs_to_batch.append((synth_cand, mp))

            neg_regex = r'(?i)\b(never|not|no|neither|nor|cannot|can\'t|won\'t|doesn\'t|don\'t|discards?|avoids?|rejects?|fails?|false|incorrect|incompatible|inefficient|unnecessary|unneeded|pointless|interchangeable|same\s+thing)\b'
            # Contradiction candidates (evaluated only on atomic individual sentences)
            contra_candidates: List[Tuple[int, str]] = []
            for s_idx in range(num_sentences):
                s_text = student_sentences[s_idx]
                s_sim = float(sims[s_idx]) if s_idx < len(sims) else None
                if s_sim is None:
                    continue
                s_tokens = cls._extract_content_tokens(s_text)
                has_prop_overlap = bool(s_tokens & (prop_tokens | distinctive_prop_tokens))
                if not ((s_sim >= 0.45) or (s_sim >= 0.28 and has_prop_overlap)):
                    continue
                if not has_prop_overlap and s_sim < 0.55:
                    continue

                # Rule 2A: Never evaluate contradiction if candidate is not conceptually grounded in proposition
                if not cls._is_conceptually_related(s_text, prop, s_sim, distinctive_prop_tokens, prop_tokens):
                    continue

                # Symmetric Table-vs-Prose Contradiction Isolation Guard
                s_subj = cls._extract_linearized_subject(s_text, known_table_headers)
                if prop_subj is not None:
                    # Case B: Rubric proposition is a linearized table row or entity specification
                    if s_subj is not None:
                        if s_subj[1].lower() != prop_subj[1].lower():
                            continue
                    else:
                        if prop_subj[1].lower() not in s_text.lower():
                            continue
                else:
                    # Case A: Rubric proposition is prose (prop_subj is None)
                    if s_subj is not None:
                        # Candidate is a linearized table row or entity specification.
                        # Skip contradiction unless prop explicitly mentions the table row's subject entity
                        if s_subj[1].lower() not in prop.lower():
                            continue

                s_emb = cand_embs[s_idx] if s_idx < len(cand_embs) else ModelsLoader.encode_texts([s_text])[0]

                # Intra-Criterion Cross-Proposition Affinity Guard (Rule 2B):
                # If candidate is more similar to a sibling proposition within the same criterion,
                # skip if candidate has no exclusive lexical overlap with this proposition and is more similar to the sibling
                if sibling_prop_embs is not None and len(sibling_prop_embs) > 0:
                    other_prop_sims = cosine_similarity([s_emb], sibling_prop_embs)[0]
                    if len(other_prop_sims) > 0:
                        max_sib_sim = float(other_prop_sims.max())
                        sib_tokens = set().union(*(cls._extract_content_tokens(sib) for sib in sibling_props)) if sibling_props else set()
                        exclusive_dist_prop_toks = (distinctive_prop_tokens if distinctive_prop_tokens else prop_tokens) - sib_tokens
                        has_exclusive_dist_overlap = bool(s_tokens & exclusive_dist_prop_toks) if exclusive_dist_prop_toks else has_prop_overlap
                        sib_dist_tokens = sib_tokens - q_tokens - prop_tokens
                        has_sib_exclusive_overlap = bool(s_tokens & sib_dist_tokens) if sib_dist_tokens else False
                        if not has_exclusive_dist_overlap and (max_sib_sim > s_sim or has_sib_exclusive_overlap):
                            continue
                        if not has_prop_overlap and max_sib_sim > s_sim + 0.08:
                            continue

                # Cross-criterion isolation
                if not bool(re.search(neg_regex, s_text)) and all_criteria_descriptions:
                    has_other_crit_exclusive = False
                    current_crit_toks = cls._extract_content_tokens(criterion_description)
                    for other_cname, other_cdesc in all_criteria_descriptions.items():
                        if other_cname != criterion_name and other_cdesc and other_cdesc.strip():
                            other_crit_toks = cls._extract_content_tokens(other_cdesc)
                            exclusive_toks = other_crit_toks - current_crit_toks
                            if len(s_tokens & exclusive_toks) >= 1:
                                dist_prop_toks = distinctive_prop_tokens if distinctive_prop_tokens else prop_tokens
                                overlap = s_tokens & dist_prop_toks
                                base_overlap = {re.sub(r'(?:ing|ed|es|s)$', '', t) for t in overlap}
                                if len(base_overlap) < 2:
                                    has_other_crit_exclusive = True
                                    break
                    if has_other_crit_exclusive:
                        continue

                if prop_other_embs is not None and len(prop_other_embs) > 0:
                    other_sims = cosine_similarity([s_emb], prop_other_embs)[0]
                    if len(other_sims) > 0 and not has_prop_overlap and float(other_sims.max()) >= s_sim:
                        continue

                contra_candidates.append((s_idx, s_text))

            seen_cands = set()
            unique_contra_candidates = []
            for c_idx, c_text in contra_candidates:
                if c_text not in seen_cands:
                    seen_cands.add(c_text)
                    unique_contra_candidates.append((c_idx, c_text))
            unique_contra_candidates = unique_contra_candidates[:10]

            contrast_clauses = [cl.strip() for cl in re.split(r'(?i)\b(?:whereas|while|unlike|but)\b', prop) if len(cl.strip()) > 8]
            for _, c_text in unique_contra_candidates:
                fwd_pairs_to_batch.append((c_text, prop))
                if len(contrast_clauses) >= 2:
                    for cl in contrast_clauses:
                        fwd_pairs_to_batch.append((c_text, cl))

            prop_precomputed.append({
                "prop": prop,
                "prop_emb": prop_emb,
                "sims": sims,
                "best_idx": best_idx,
                "best_sim": best_sim,
                "best_cand": best_cand,
                "synth_cand": synth_cand,
                "synth_sim": synth_sim,
                "prop_tokens": prop_tokens,
                "distinctive_prop_tokens": distinctive_prop_tokens,
                "aligned_model_props": aligned_model_props,
                "augmented_distinctive_tokens": augmented_distinctive_tokens,
                "distinctive_overlap": distinctive_overlap,
                "distinctive_ratio": distinctive_ratio,
                "candidate_indices": candidate_indices,
                "mp_indices_dict": mp_indices_dict,
                "unique_contra_candidates": unique_contra_candidates,
                "prop_other_embs": prop_other_embs,
                "sibling_prop_embs": sibling_prop_embs,
                "sibling_props": sibling_props,
                "prop_subj": prop_subj
            })

        return prop_precomputed, fwd_pairs_to_batch

    @classmethod
    def _collect_reverse_nli_pairs(
        cls,
        *,
        prop_precomputed: List[Dict[str, Any]],
        candidate_windows: List[str],
        student_sentences: List[str],
        num_sentences: int,
        q_tokens: Set[str],
        known_table_headers: Set[str],
        is_proportional: bool,
    ) -> List[Tuple[str, str]]:
        """
        After the forward NLI batch: every reverse (proposition, answer span) pair to
        score with NLI, as one batch. Reads forward results from the NLI cache and
        records "has_table_attr_conflict" in each proposition's meta dict.
        """
        rev_pairs_to_batch: List[Tuple[str, str]] = []
        for meta in prop_precomputed:
            prop = meta["prop"]
            prop_subj = meta.get("prop_subj")
            candidate_indices = meta["candidate_indices"]
            sims = meta["sims"]
            best_cand = meta["best_cand"]
            best_sim = meta["best_sim"]
            synth_cand = meta.get("synth_cand")
            synth_sim = meta.get("synth_sim", 0.0)
            augmented_distinctive_tokens = meta["augmented_distinctive_tokens"]
            distinctive_prop_tokens = meta["distinctive_prop_tokens"]
            prop_tokens = meta["prop_tokens"]
            aligned_model_props = meta["aligned_model_props"]
            mp_indices_dict = meta["mp_indices_dict"]
            sibling_props = meta.get("sibling_props", [])

            best_ent_cand = best_cand
            best_ent_sim = best_sim
            best_fwd_ent = 0.0
            cand_prop_nli = {}
            for cand_i in candidate_indices:
                cand_subj = cls._extract_linearized_subject(candidate_windows[cand_i], known_table_headers)
                if prop_subj is not None and cand_subj is not None and prop_subj[1].lower() != cand_subj[1].lower():
                    if prop_subj[1].lower() not in candidate_windows[cand_i].lower():
                        continue
                r = ModelsLoader._nli_cache.get((candidate_windows[cand_i], prop))
                if r:
                    cand_prop_nli[cand_i] = r
                    c_contra = r["contradiction"]
                    c_ent = r["entailment"]
                    is_invalid_ent = (c_ent < 0.40) and ((c_contra >= 0.70 and c_contra > c_ent) or (c_contra >= 0.60 and c_contra > c_ent and c_ent < 0.30))
                    if not is_invalid_ent:
                        if c_ent > best_fwd_ent:
                            best_fwd_ent = c_ent
                            best_ent_cand = candidate_windows[cand_i]
                            best_ent_sim = float(sims[cand_i])

            if synth_cand is not None:
                r_synth = ModelsLoader._nli_cache.get((synth_cand, prop))
                if r_synth:
                    sc_contra = r_synth["contradiction"]
                    sc_ent = r_synth["entailment"]
                    sc_invalid = (sc_ent < 0.40) and ((sc_contra >= 0.70 and sc_contra > sc_ent) or (sc_contra >= 0.60 and sc_contra > sc_ent and sc_ent < 0.30))
                    if not sc_invalid and sc_ent > best_fwd_ent:
                        best_fwd_ent = sc_ent
                        best_ent_cand = synth_cand
                        best_ent_sim = synth_sim

            # Precompute structured table attribute conflict flag for aligned_model_props gating
            # Evaluated strictly on single atomic sentences with exact entity equality
            has_table_attr_conflict = False
            if prop_subj is not None:
                entity_lower = prop_subj[1].strip().lower()
                for s_text in student_sentences:
                    s_subj_chk = cls._extract_linearized_subject(s_text, known_table_headers)
                    if s_subj_chk is not None and s_subj_chk[1].strip().lower() == entity_lower:
                        if cls._find_table_attr_conflicts(prop, s_text, known_table_headers):
                            has_table_attr_conflict = True
                            break
            meta["has_table_attr_conflict"] = has_table_attr_conflict

            if aligned_model_props:
                has_prop_contra = has_table_attr_conflict
                if not has_prop_contra:
                    for cand_i in candidate_indices:
                        cand_subj = cls._extract_linearized_subject(candidate_windows[cand_i], known_table_headers)
                        is_match = False
                        if prop_subj is not None:
                            p_ent_norm = prop_subj[1].strip().lower()
                            if cand_i < num_sentences:
                                is_match = (cand_subj is not None and cand_subj[1].strip().lower() == p_ent_norm)
                            else:
                                is_match = any(
                                    (seg_s is not None and seg_s[1].strip().lower() == p_ent_norm)
                                    for seg_s in (
                                        cls._extract_linearized_subject(seg, known_table_headers)
                                        for seg in cls._split_sentences(candidate_windows[cand_i])
                                    )
                                )
                        else:
                            cand_tokens = cls._extract_content_tokens(candidate_windows[cand_i])
                            if len(cand_tokens & (prop_tokens - q_tokens)) >= 2:
                                is_match = True
                        if is_match:
                            r = cand_prop_nli.get(cand_i) or ModelsLoader._nli_cache.get((candidate_windows[cand_i], prop))
                            if r and r["contradiction"] >= 0.45:
                                is_paraphrase_ok = (
                                    prop_subj is None
                                    and cand_subj is None
                                    and cls._is_same_polarity_paraphrase(
                                        candidate_windows[cand_i], prop, float(sims[cand_i]),
                                        cls._extract_content_tokens(candidate_windows[cand_i]),
                                        prop_tokens, distinctive_prop_tokens
                                    )
                                )
                                if not is_paraphrase_ok:
                                    has_prop_contra = True
                                    break
                if not has_prop_contra:
                    for c_idx_u, c_text in meta["unique_contra_candidates"]:
                        c_subj = cls._extract_linearized_subject(c_text, known_table_headers)
                        is_match = False
                        if prop_subj is not None:
                            is_match = (c_subj is not None and c_subj[1].strip().lower() == prop_subj[1].strip().lower())
                        else:
                            c_tokens = cls._extract_content_tokens(c_text)
                            if len(c_tokens & (prop_tokens - q_tokens)) >= 2:
                                is_match = True
                        if is_match:
                            r = ModelsLoader._nli_cache.get((c_text, prop))
                            if r and r["contradiction"] >= 0.45:
                                c_sim_u = float(sims[c_idx_u]) if c_idx_u < len(sims) else None
                                is_paraphrase_ok = (
                                    prop_subj is None
                                    and c_subj is None
                                    and cls._is_same_polarity_paraphrase(
                                        c_text, prop, c_sim_u,
                                        cls._extract_content_tokens(c_text),
                                        prop_tokens, distinctive_prop_tokens
                                    )
                                )
                                if not is_paraphrase_ok:
                                    has_prop_contra = True
                                    break

                if not has_prop_contra:
                    for mp, _, _ in aligned_model_props:
                        mp_indices = mp_indices_dict.get(mp, [])
                        for cand_i in mp_indices:
                            cand_subj = cls._extract_linearized_subject(candidate_windows[cand_i], known_table_headers)
                            if prop_subj is not None and cand_subj is not None and prop_subj[1].lower() != cand_subj[1].lower():
                                if prop_subj[1].lower() not in candidate_windows[cand_i].lower():
                                    continue
                            r = ModelsLoader._nli_cache.get((candidate_windows[cand_i], mp))
                            if r:
                                c_contra = r["contradiction"]
                                c_ent = r["entailment"]
                                is_invalid_ent = (c_ent < 0.40) and ((c_contra >= 0.70 and c_contra > c_ent) or (c_contra >= 0.60 and c_contra > c_ent and c_ent < 0.30))
                                direct_r = cand_prop_nli.get(cand_i) or ModelsLoader._nli_cache.get((candidate_windows[cand_i], prop))
                                is_direct_prop_contra = bool(
                                    direct_r and (
                                        (direct_r["contradiction"] >= 0.35 and direct_r["contradiction"] > direct_r["entailment"])
                                        or (direct_r["contradiction"] > direct_r["entailment"] and direct_r["entailment"] < 0.20)
                                    )
                                )
                                if not is_invalid_ent and not is_direct_prop_contra:
                                    cand_to_prop_sim = float(sims[cand_i])
                                    if cand_to_prop_sim >= 0.35 or cls._is_conceptually_related(candidate_windows[cand_i], prop, cand_to_prop_sim, augmented_distinctive_tokens, prop_tokens):
                                        if c_ent > best_fwd_ent:
                                            best_fwd_ent = c_ent
                                            best_ent_cand = candidate_windows[cand_i]
                                            best_ent_sim = cand_to_prop_sim
                        if synth_cand is not None:
                            r_sm = ModelsLoader._nli_cache.get((synth_cand, mp))
                            if r_sm:
                                sc_contra = r_sm["contradiction"]
                                sc_ent = r_sm["entailment"]
                                is_invalid_ent = (sc_ent < 0.40) and ((sc_contra >= 0.70 and sc_contra > sc_ent) or (sc_contra >= 0.60 and sc_contra > sc_ent and sc_ent < 0.30))
                                direct_sr = ModelsLoader._nli_cache.get((synth_cand, prop))
                                is_direct_prop_contra = bool(
                                    direct_sr and (
                                        (direct_sr["contradiction"] >= 0.35 and direct_sr["contradiction"] > direct_sr["entailment"])
                                        or (direct_sr["contradiction"] > direct_sr["entailment"] and direct_sr["entailment"] < 0.20)
                                    )
                                )
                                if not is_invalid_ent and not is_direct_prop_contra:
                                    if synth_sim >= 0.35 or cls._is_conceptually_related(synth_cand, prop, synth_sim, augmented_distinctive_tokens, prop_tokens):
                                        if sc_ent > best_fwd_ent:
                                            best_fwd_ent = sc_ent
                                            best_ent_cand = synth_cand
                                            best_ent_sim = synth_sim

            ent_score = best_fwd_ent

            if not is_proportional and ent_score < 0.65:
                rev_indices = [i for i, cand_w in enumerate(candidate_windows) if sims[i] >= 0.50]
                rev_indices = sorted(rev_indices, key=lambda idx: sims[idx], reverse=True)[:5]
                for i in rev_indices:
                    rev_pairs_to_batch.append((prop, candidate_windows[i]))
                if synth_cand is not None and synth_sim >= 0.50:
                    rev_pairs_to_batch.append((prop, synth_cand))

            is_concept_grounded = bool(
                (best_ent_cand and cls._is_conceptually_related(best_ent_cand, prop, best_ent_sim, augmented_distinctive_tokens, prop_tokens))
                or (best_cand and cls._is_conceptually_related(best_cand, prop, best_sim, augmented_distinctive_tokens, prop_tokens))
                or (best_sim >= 0.68)
                or (best_sim >= 0.45 and meta["distinctive_ratio"] >= 0.40 and bool(meta["distinctive_overlap"]))
            )

            if is_concept_grounded and (ent_score >= 0.55 or best_fwd_ent >= 0.65):
                verify_cand = best_ent_cand or best_cand
                if verify_cand:
                    rev_pairs_to_batch.append((prop, verify_cand))

            for _, c_text in meta["unique_contra_candidates"]:
                rev_pairs_to_batch.append((prop, c_text))

            if sibling_props:
                for _, c_text in meta["unique_contra_candidates"]:
                    c_tokens = cls._extract_content_tokens(c_text)
                    for sp in sibling_props:
                        sp_toks = cls._extract_content_tokens(sp)
                        if c_tokens & sp_toks:
                            rev_pairs_to_batch.append((sp, c_text))

        return rev_pairs_to_batch
