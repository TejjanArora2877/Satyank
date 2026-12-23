"""
Whether the answer contradicts an expected proposition: table-row conflicts,
affirmative inversions, negated candidates and revocation of contradicted credit.

Part of GradingEngine (see engine.py); methods are called through cls.
"""
import re
from typing import List, Dict, Tuple, Optional, Set

from sklearn.metrics.pairwise import cosine_similarity

from backend.app.services.models_loader import ModelsLoader
from backend.app.services.grading.polarity import _FUNCTION_WORDS


class ContradictionsMixin:
    # Wording that turns an affirmative sentence into a misconception ("only", "never", "without", ...)
    _MISCONCEPTION_CUE = re.compile(
        r'(?i)\b(only|never|cannot|can\'t|without|always|exclusively|same\s+key|ignore|reject|pull[\s-]+power|unplug)\b'
    )

    @classmethod
    def _same_lead_subject(cls, text_a, prop) -> bool:
        """Both start with the same subject word ("Confidentiality is not ..." / "Confidentiality protects ...")."""
        wa, _ = cls._lead_words(text_a)
        wb, _ = cls._lead_words(prop)
        return bool(wa and wb) and wa[0].lower() == wb[0].lower() and wa[0].lower() not in _FUNCTION_WORDS

    @classmethod
    def _asymmetric_nli_conflict(cls, c_text, prop, c_ent, known_table_headers) -> bool:
        """
        Forward NLI can report entailment for a misconception that shares the proposition's
        wording ("moving objects slow down and stop without any external forces" ->
        "an object remains at rest ... unless acted upon by a net external force"), while
        the reverse direction is a near-certain contradiction. With a misconception cue in
        the sentence, the reverse direction decides.
        """
        if c_ent < 0.35 or not cls._MISCONCEPTION_CUE.search(c_text or ""):
            return False
        rev = ModelsLoader._nli_cache.get((prop, c_text))
        if rev is None:
            rev = cls._predict_nli_batch([(prop, c_text)], known_table_headers)[0]
        return rev["contradiction"] >= 0.97 and rev["entailment"] <= 0.02

    @staticmethod
    def _revoke_contradicted_model_aligned_props(
        *,
        model_aligned_only_props: Set[str],
        prop_max_rev_contra: Dict[str, Tuple[float, str]],
        demonstrated_props: Set[str],
        prop_mult_map: Dict[str, float],
        present_concepts: List[str],
        missing_concepts: List[str],
        contradictions_found: List[str],
    ) -> None:
        """
        Post-contradiction verification for auxiliary model-aligned propositions: a
        proposition demonstrated only through the model answer, but contradicted (named
        in contradictions_found, or reverse-NLI contradiction >= 0.70 with a student
        candidate), loses its credit, so swapped or contradicted rows never keep leaked
        credit. Updates the given collections in place.
        """
        for prop in list(model_aligned_only_props):
            is_in_contra = any(prop in msg for msg in contradictions_found)
            max_rev_c, rev_cand = prop_max_rev_contra.get(prop, (0.0, ""))
            has_high_rev_contra = (max_rev_c >= 0.70)
            if is_in_contra or has_high_rev_contra:
                demonstrated_props.discard(prop)
                prop_mult_map[prop] = 0.0
                if prop in present_concepts:
                    present_concepts.remove(prop)
                if prop not in missing_concepts:
                    missing_concepts.append(prop)
                if not is_in_contra and rev_cand:
                    contra_msg = f"Student stated '{rev_cand[:80]}...' which contradicts expected concept '{prop}'"
                    if contra_msg not in contradictions_found:
                        contradictions_found.append(contra_msg)

    @classmethod
    def _table_attribute_conflict(
        cls,
        *,
        best_ent_cand,
        cand,
        contradictions_found,
        ent_score,
        is_concept_grounded,
        is_contradiction,
        is_prop_demonstrated,
        known_table_headers,
        model_aligned_only_props,
        prop,
        prop_subj,
        student_sentences,
    ):
        """
        Attribute-value check for linearised table rows, on single sentences naming the same
        entity: a conflicting attribute value is a contradiction; a sentence matching every
        attribute (and no conflict) demonstrates the proposition.

        Returns best_ent_cand, cand, ent_score, is_concept_grounded, is_contradiction, is_prop_demonstrated.
        """
        # Structured Attribute-Value Verification & Conflict Check for Linearized Table Rows
        # Evaluated strictly on single atomic sentences with exact entity equality
        if prop_subj is not None:
            entity_lower = prop_subj[1].strip().lower()
            prop_attrs_for_ent = cls._extract_linearized_attr_values(prop, known_table_headers)
            m_unlabeled_seg0 = re.match(r'^(?:(?:\d+[\.\)]|[-*•])\s*)*[^:;]+:\s*([^:;]+);', prop.strip())
            unlabeled_seg0_val = m_unlabeled_seg0.group(1).strip() if m_unlabeled_seg0 else ""
            struct_full_cand: Optional[str] = None
            for s_text in student_sentences:
                s_subj_chk = cls._extract_linearized_subject(s_text, known_table_headers)
                if s_subj_chk is not None and s_subj_chk[1].strip().lower() == entity_lower:
                    matched_cnt, attr_conflicts = cls._pair_table_attrs(prop, s_text, known_table_headers)
                    if attr_conflicts:
                        is_contradiction = True
                        cand = s_text
                        contra_msg = f"Student stated '{cand[:80]}...' which contradicts expected concept '{prop}'"
                        if contra_msg not in contradictions_found:
                            contradictions_found.append(contra_msg)
                        model_aligned_only_props.discard(prop)
                        break
                    if prop_attrs_for_ent and matched_cnt >= len(prop_attrs_for_ent) and struct_full_cand is None:
                        u0_ok = True
                        if unlabeled_seg0_val:
                            u0_toks = cls._extract_content_tokens(unlabeled_seg0_val)
                            s_toks = cls._extract_content_tokens(s_text)
                            cand_vals = list(cls._extract_linearized_attr_values(s_text, known_table_headers).values())
                            u0_ok = (
                                not u0_toks
                                or bool(u0_toks & s_toks)
                                or any(cls._attribute_value_relation(unlabeled_seg0_val, cv) == "consistent" for cv in cand_vals)
                            )
                        if u0_ok:
                            struct_full_cand = s_text
            if not is_contradiction and struct_full_cand is not None:
                ent_score = max(ent_score, 1.0)
                best_ent_cand = struct_full_cand
                is_concept_grounded = True
                is_prop_demonstrated = True
        return (
            best_ent_cand,
            cand,
            ent_score,
            is_concept_grounded,
            is_contradiction,
            is_prop_demonstrated,
        )

    @classmethod
    def _affirmative_inversion_check(
        cls,
        *,
        best_cand,
        best_ent_cand,
        best_ent_cand_idx,
        best_ent_sim,
        best_fwd_ent,
        cand,
        cand_prop_nli,
        criterion_name,
        contradictions_found,
        distinctive_prop_tokens,
        ent_score,
        is_concept_grounded,
        is_contradiction,
        is_prop_demonstrated,
        known_table_headers,
        num_sentences,
        prop,
        prop_max_rev_contra,
        prop_subj,
        prop_tokens,
        q_tokens,
        sibling_props,
    ):
        """
        Whether an apparently entailing candidate is an affirmative misconception or an
        inversion of the proposition rather than a statement of it.

        Returns cand, is_contradiction, is_prop_demonstrated.
        """
        # Verify if apparent high forward entailment is an affirmative misconception / inversion
        if not is_contradiction and is_concept_grounded and (ent_score >= 0.55 or best_fwd_ent >= 0.65):
            verify_cand = best_ent_cand or best_cand
            if cls._other_variant_sentence(verify_cand, prop, criterion_name):
                verify_cand = None  # about another named variant: neither inversion nor support
            if verify_cand:
                # Symmetric Table-vs-Prose Contradiction Isolation Guard
                is_sibling_table_cand = False
                v_subj = cls._extract_linearized_subject(verify_cand, known_table_headers)
                if prop_subj is not None:
                    if v_subj is not None:
                        if v_subj[1].lower() != prop_subj[1].lower():
                            is_sibling_table_cand = True
                    elif prop_subj[1].lower() not in verify_cand.lower():
                        is_sibling_table_cand = True
                else:
                    if v_subj is not None and v_subj[1].lower() not in prop.lower():
                        is_sibling_table_cand = True

                if is_sibling_table_cand or cls._same_entity_table_attrs_consistent(prop, prop_subj, verify_cand, known_table_headers):
                    is_prop_demonstrated = (best_fwd_ent >= 0.50 or ent_score >= 0.50)
                elif prop_subj is None and v_subj is None and (
                    cls._is_scope_boundary_or_motivational(verify_cand)
                    or (best_ent_cand_idx is not None and best_ent_cand_idx >= num_sentences)
                    or len(cls._split_sentences(verify_cand)) > 1
                ):
                    is_prop_demonstrated = True
                else:
                    v_tokens = cls._extract_content_tokens(verify_cand)
                    sib_tokens = set().union(*(cls._extract_content_tokens(sib) for sib in sibling_props)) if sibling_props else set()
                    p_exclusive = (distinctive_prop_tokens if distinctive_prop_tokens else prop_tokens) - sib_tokens
                    sib_exclusive = sib_tokens - q_tokens - prop_tokens
                    is_swapped_entity = bool(v_tokens & sib_exclusive) and not bool(v_tokens & p_exclusive) if (sib_exclusive and p_exclusive) else False

                    cand_fwd_r = cand_prop_nli.get(best_ent_cand_idx) if best_ent_cand_idx is not None else None
                    if cand_fwd_r is None:
                        cand_fwd_r = cls._predict_nli_batch([(verify_cand, prop)], known_table_headers)[0]
                    cand_fwd_ent = cand_fwd_r["entailment"]
                    cand_fwd_contra = cand_fwd_r["contradiction"]

                    rev_check = cls._predict_nli_batch([(prop, verify_cand)], known_table_headers)[0]
                    rev_check_c = rev_check.get("contradiction", 0.0)
                    if rev_check_c > prop_max_rev_contra.get(prop, (0.0, ""))[0]:
                        prop_max_rev_contra[prop] = (rev_check_c, verify_cand)
                    if (rev_check["contradiction"] >= 0.60 or (is_swapped_entity and rev_check["contradiction"] >= 0.40)) and rev_check["contradiction"] > rev_check["entailment"]:
                        # Guard A: Conditional / Contrapositive Framing Guard
                        has_conditional = bool(re.search(r'(?i)\b(without|unless|absent|if\s+not)\b', verify_cand))
                        dist_prop_toks = distinctive_prop_tokens if distinctive_prop_tokens else prop_tokens
                        base_dist_overlap = {re.sub(r'(?:ing|ed|es|s)$', '', t) for t in (v_tokens & dist_prop_toks)}
                        is_contrapositive = has_conditional and len(base_dist_overlap) >= 3 and cand_fwd_contra < 0.35

                        # Guard B: Multi-Clause Contrastive Proposition Guard
                        contrast_clauses = [cl.strip() for cl in re.split(r'(?i)\b(?:whereas|while|unlike|but)\b', prop) if len(cl.strip()) > 8]
                        is_contrast_subclause_entailed = False
                        if len(contrast_clauses) >= 2:
                            for cl in contrast_clauses:
                                cl_r = ModelsLoader._nli_cache.get((verify_cand, cl))
                                if cl_r is None:
                                    cl_r = cls._predict_nli_batch([(verify_cand, cl)], known_table_headers)[0]
                                if cl_r["entailment"] >= 0.60 and cl_r["entailment"] > cl_r["contradiction"]:
                                    is_contrast_subclause_entailed = True
                                    break

                        # Reverse NLI Elaboration Guard (Rule 2C):
                        # If forward NLI is already strongly entailed (best_fwd_ent >= 0.62)
                        # and candidate does not contain explicit polarity-inverting qualifiers or swapped sibling entities,
                        # treat as a valid detailed elaboration (do NOT override with contradiction).
                        has_polarity_inversion = bool(re.search(
                            r'(?i)\b(only|never|cannot|can\'t|without|always|exclusively|ignore|reject|pull[\s-]+power|unplug)\b',
                            verify_cand
                        )) or is_swapped_entity
                        if is_contrapositive:
                            has_polarity_inversion = False

                        # Same-Polarity Paraphrase Guard in verify_cand:
                        # Uses unified _is_same_polarity_paraphrase check (>= 0.52 cosine_sim + >= 2 distinctive tokens,
                        # zero explicit negation markers, no polarity/antonym/math conflicts) or legacy >= 0.70 alignment.
                        v_neg_count = len(cls.NEG_MARKER_PATTERN.findall(verify_cand))
                        prop_neg_count = len(cls.NEG_MARKER_PATTERN.findall(prop))
                        v_same_polarity = (v_neg_count == prop_neg_count)
                        v_high_alignment = (best_fwd_ent >= 0.55 or cand_fwd_ent >= 0.55 or ent_score >= 0.55 or (best_ent_sim is not None and best_ent_sim >= 0.70))
                        is_same_polarity_paraphrase = (
                            (
                                prop_subj is None
                                and v_subj is None
                                and cls._is_same_polarity_paraphrase(
                                    verify_cand, prop, best_ent_sim, v_tokens, prop_tokens,
                                    distinctive_prop_tokens, has_polarity_inversion=has_polarity_inversion
                                )
                            )
                            or (
                                v_same_polarity
                                and v_high_alignment
                                and not has_polarity_inversion
                                and cand_fwd_contra < 0.35
                            )
                        )

                        # Guard D: Motivational / Scope-Boundary Clause Guard in verify_cand
                        is_v_motivational_guard = (
                            prop_subj is None
                            and v_subj is None
                            and cls._is_scope_boundary_or_motivational(verify_cand)
                        )

                        if is_contrapositive or is_contrast_subclause_entailed or is_same_polarity_paraphrase or is_v_motivational_guard or ((best_fwd_ent >= 0.62 or cand_fwd_ent >= 0.62 or ent_score >= 0.62) and cand_fwd_contra < 0.25 and not has_polarity_inversion):
                            is_prop_demonstrated = True
                        else:
                            is_contradiction = True
                            cand = verify_cand
                            contradictions_found.append(
                                f"Student stated '{cand[:80]}...' which contradicts expected concept '{prop}'"
                            )
                    else:
                        is_prop_demonstrated = True
            else:
                is_prop_demonstrated = True
        return (
            cand,
            is_contradiction,
            is_prop_demonstrated,
        )

    @classmethod
    def _negated_candidate_contradiction(
        cls,
        *,
        all_criteria_descriptions,
        best_ent_cand,
        best_fwd_ent,
        cand,
        cand_embs,
        contradictions_found,
        criterion_description,
        criterion_name,
        distinctive_prop_tokens,
        ent_score,
        enum_items,
        is_contradiction,
        is_prop_demonstrated,
        is_proportional,
        known_table_headers,
        model_aligned_only_props,
        num_sentences,
        prop,
        prop_emb,
        prop_max_rev_contra,
        prop_subj,
        prop_tokens,
        q_tokens,
        sibling_prop_embs,
        sibling_props,
        sims,
        unique_contra_candidates,
    ):
        """
        Contradiction check across the candidate windows that may contradict the proposition
        (negated and affirmative), unless a contradiction was already found.

        Returns cand, is_contradiction.
        """
        neg_regex = r'(?i)\b(never|not|no|neither|nor|cannot|can\'t|won\'t|doesn\'t|don\'t|discards?|avoids?|rejects?|fails?|false|incorrect|incompatible|inefficient|unnecessary|unneeded|pointless|interchangeable|same\s+thing)\b'

        if unique_contra_candidates and not is_contradiction:
            contra_pairs = [(c_text, prop) for _, c_text in unique_contra_candidates]
            contra_results = cls._predict_nli_batch(contra_pairs, known_table_headers) if contra_pairs else []
            for (c_idx, c_text), r in zip(unique_contra_candidates, contra_results):
                if cls._candidate_contradicts(
                    all_criteria_descriptions=all_criteria_descriptions,
                    best_ent_cand=best_ent_cand,
                    best_fwd_ent=best_fwd_ent,
                    c_idx=c_idx,
                    c_text=c_text,
                    cand_embs=cand_embs,
                    contradictions_found=contradictions_found,
                    criterion_description=criterion_description,
                    criterion_name=criterion_name,
                    distinctive_prop_tokens=distinctive_prop_tokens,
                    ent_score=ent_score,
                    enum_items=enum_items,
                    is_prop_demonstrated=is_prop_demonstrated,
                    is_proportional=is_proportional,
                    known_table_headers=known_table_headers,
                    model_aligned_only_props=model_aligned_only_props,
                    neg_regex=neg_regex,
                    num_sentences=num_sentences,
                    prop=prop,
                    prop_emb=prop_emb,
                    prop_max_rev_contra=prop_max_rev_contra,
                    prop_subj=prop_subj,
                    prop_tokens=prop_tokens,
                    q_tokens=q_tokens,
                    r=r,
                    sibling_prop_embs=sibling_prop_embs,
                    sibling_props=sibling_props,
                    sims=sims,
                ):
                    is_contradiction = True
                    cand = c_text
                    break
        return (
            cand,
            is_contradiction,
        )

    @classmethod
    def _candidate_contradicts(
        cls,
        *,
        all_criteria_descriptions,
        best_ent_cand,
        best_fwd_ent,
        c_idx,
        c_text,
        cand_embs,
        contradictions_found,
        criterion_description,
        criterion_name,
        distinctive_prop_tokens,
        ent_score,
        enum_items,
        is_prop_demonstrated,
        is_proportional,
        known_table_headers,
        model_aligned_only_props,
        neg_regex,
        num_sentences,
        prop,
        prop_emb,
        prop_max_rev_contra,
        prop_subj,
        prop_tokens,
        q_tokens,
        r,
        sibling_prop_embs,
        sibling_props,
        sims,
    ) -> bool:
        """
        Whether this candidate window contradicts the proposition: guard rules first, then
        the reverse-NLI check for model-aligned propositions, then the decision for a
        demonstrated or an undemonstrated proposition. A contradiction is recorded in
        contradictions_found; prop_max_rev_contra keeps the strongest reverse contradiction.
        """
        c_contra = r["contradiction"]
        c_ent = r["entailment"]
        c_tokens = cls._extract_content_tokens(c_text)
        is_explicit_neg = bool(re.search(neg_regex, c_text))
        if cls._contradiction_ruled_out(
            all_criteria_descriptions=all_criteria_descriptions,
            best_ent_cand=best_ent_cand,
            best_fwd_ent=best_fwd_ent,
            c_contra=c_contra,
            c_ent=c_ent,
            c_idx=c_idx,
            c_text=c_text,
            c_tokens=c_tokens,
            cand_embs=cand_embs,
            criterion_description=criterion_description,
            criterion_name=criterion_name,
            distinctive_prop_tokens=distinctive_prop_tokens,
            ent_score=ent_score,
            enum_items=enum_items,
            is_explicit_neg=is_explicit_neg,
            is_proportional=is_proportional,
            known_table_headers=known_table_headers,
            neg_regex=neg_regex,
            num_sentences=num_sentences,
            prop=prop,
            prop_emb=prop_emb,
            prop_subj=prop_subj,
            prop_tokens=prop_tokens,
            q_tokens=q_tokens,
            sibling_prop_embs=sibling_prop_embs,
            sibling_props=sibling_props,
            sims=sims,
        ):
            return False

        rev_nli = ModelsLoader._nli_cache.get((prop, c_text))
        if rev_nli is None:
            rev_nli = cls._predict_nli_batch([(prop, c_text)], known_table_headers)[0]
        rev_contra_score = rev_nli.get("contradiction", 0.0)
        if rev_contra_score > prop_max_rev_contra.get(prop, (0.0, ""))[0]:
            prop_max_rev_contra[prop] = (rev_contra_score, c_text)

        # If proposition was demonstrated solely via auxiliary model answer alignment,
        # and the student's candidate sentence exhibits high Reverse NLI contradiction (>= 0.70),
        # unmask the contradiction immediately:
        if prop in model_aligned_only_props and rev_contra_score >= 0.70 and rev_contra_score > rev_nli.get("entailment", 0.0):
            cand = c_text
            contra_msg = f"Student stated '{cand[:80]}...' which contradicts expected concept '{prop}'"
            if contra_msg not in contradictions_found:
                contradictions_found.append(contra_msg)
            return True

        # Entailment Protection: If student successfully and unambiguously entails prop
        # in their submission (ent_score >= 0.55 with conceptual grounding),
        # that proposition is DEMONSTRATED. An affirmative sentence elsewhere in a multi-sentence
        # essay must NEVER wipe out a demonstrated concept! Only an explicit negation
        # with high contradiction can flag a demonstrated concept.
        # A misconception that forward NLI mistakes for entailment (both decision paths below
        # require forward contradiction to exceed forward entailment, so they cannot catch it)
        if cls._asymmetric_nli_conflict(c_text, prop, c_ent, known_table_headers):
            contra_msg = f"Student stated '{c_text[:80]}...' which contradicts expected concept '{prop}'"
            if contra_msg not in contradictions_found:
                contradictions_found.append(contra_msg)
            return True

        if is_prop_demonstrated:
            return cls._demonstrated_prop_contradicted(
                c_contra=c_contra,
                c_ent=c_ent,
                c_text=c_text,
                c_tokens=c_tokens,
                contradictions_found=contradictions_found,
                distinctive_prop_tokens=distinctive_prop_tokens,
                is_explicit_neg=is_explicit_neg,
                known_table_headers=known_table_headers,
                prop=prop,
                prop_tokens=prop_tokens,
            )
        return cls._undemonstrated_prop_contradicted(
            c_contra=c_contra,
            c_ent=c_ent,
            c_text=c_text,
            c_tokens=c_tokens,
            contradictions_found=contradictions_found,
            distinctive_prop_tokens=distinctive_prop_tokens,
            is_explicit_neg=is_explicit_neg,
            known_table_headers=known_table_headers,
            prop=prop,
            prop_tokens=prop_tokens,
        )

    @classmethod
    def _contradiction_ruled_out(
        cls,
        *,
        all_criteria_descriptions,
        best_ent_cand,
        best_fwd_ent,
        c_contra,
        c_ent,
        c_idx,
        c_text,
        c_tokens,
        cand_embs,
        criterion_description,
        criterion_name,
        distinctive_prop_tokens,
        ent_score,
        enum_items,
        is_explicit_neg,
        is_proportional,
        known_table_headers,
        neg_regex,
        num_sentences,
        prop,
        prop_emb,
        prop_subj,
        prop_tokens,
        q_tokens,
        sibling_prop_embs,
        sibling_props,
        sims,
    ) -> bool:
        """
        Guard rules: True when the candidate cannot contradict the proposition (not
        related to it, about another entity, criterion or sibling proposition, a
        same-polarity paraphrase, or the proposition is already entailed elsewhere).
        """
        # Named-variant guard: a sentence about another named variant ("A LEFT OUTER JOIN ..."
        # against "An INNER JOIN ...") states a different fact, not the opposite of this one
        if cls._other_variant_sentence(c_text, prop, criterion_name):
            return True

        # Rule 2A: Never evaluate contradiction if candidate is not conceptually grounded in proposition
        c_sim = float(sims[c_idx]) if c_idx < len(sims) else None
        if not cls._is_conceptually_related(c_text, prop, c_sim, distinctive_prop_tokens, prop_tokens):
            return True

        # Symmetric Table-vs-Prose & Authoritative Same-Entity Isolation Guard
        c_subj = cls._extract_linearized_subject(c_text, known_table_headers)
        if prop_subj is not None:
            # Case B: Rubric proposition is a linearized table row or entity specification
            if c_subj is not None:
                if c_subj[1].strip().lower() != prop_subj[1].strip().lower():
                    return True
                # Authoritative table attribute-value verification: when matching-entity
                # rows share parseable attributes and exhibit zero value conflicts,
                # skip DeBERTa forward/Reverse NLI contradiction checks on formatting diffs.
                if cls._same_entity_table_attrs_consistent(prop, prop_subj, c_text, known_table_headers):
                    return True
            else:
                if prop_subj[1].lower() not in c_text.lower():
                    return True
        else:
            # Case A: Rubric proposition is prose (prop_subj is None)
            if c_subj is not None:
                # Candidate is a linearized table row or entity specification.
                # Skip contradiction unless prop explicitly mentions the table row's subject entity
                if c_subj[1].lower() not in prop.lower():
                    return True
            else:
                # Single-Sentence Evaluation for Prose-vs-Prose Reverse NLI:
                # Skip 2-sentence composite windows / multi-sentence candidates so negated
                # clauses in one sentence cannot borrow content tokens from an adjacent sentence.
                if c_idx >= num_sentences or len(cls._split_sentences(c_text)) > 1:
                    return True

        # Intra-Criterion Cross-Proposition Affinity Guard (Rule 2B)
        c_has_overlap = bool(c_tokens & (prop_tokens | distinctive_prop_tokens))

        # Lexical Grounding Guard on Prose Propositions:
        # When both prop and candidate are prose (prop_subj is None and c_subj is None),
        # require at least 1 shared non-question content token between c_text and prop
        # even when c_text contains explicit negation cues (prevents unrelated negative
        # claims from contradicting atomic rubric clauses sharing 0 content tokens).
        # Additionally, when best_entailment < 0.35 and neither sentence has an explicit
        # negation cue, require >= 2 shared content tokens (unless c_contra >= 0.90).
        best_entailment = max(best_fwd_ent, ent_score)
        if prop_subj is None and c_subj is None:
            target_prop_toks = (distinctive_prop_tokens if distinctive_prop_tokens else prop_tokens) - q_tokens
            if not target_prop_toks:
                target_prop_toks = prop_tokens - q_tokens
            shared_tokens = c_tokens & target_prop_toks
            # ... unless it is a strong explicit negation of the proposition's own subject, whose
            # only shared word is that subject and is also in the question ("Confidentiality is
            # not a useful objective ..." against "Confidentiality protects information ...")
            if target_prop_toks and not shared_tokens and not (
                is_explicit_neg and c_contra >= 0.90 and cls._same_lead_subject(c_text, prop)
            ):
                return True
            if best_entailment < 0.35:
                neg_cue_pattern = r'(?i)\b(?:not|never|no|none|neither|nor|cannot|can\'t|won\'t|don\'t|doesn\'t|didn\'t|isn\'t|aren\'t|wasn\'t|weren\'t|without|impossible|false|incorrect|wrong|invalid|undecidable|uncomputable|intractable)\b'
                has_neg_cue = bool(re.search(neg_cue_pattern, c_text) or re.search(neg_cue_pattern, prop))
                if not has_neg_cue and len(target_prop_toks) >= 2 and len(shared_tokens) < 2 and c_contra < 0.90:
                    return True
        if sibling_prop_embs is not None and len(sibling_prop_embs) > 0:
            c_emb = cand_embs[c_idx] if c_idx < len(cand_embs) else ModelsLoader.encode_texts([c_text])[0]
            if c_sim is None:
                c_sim = float(cosine_similarity([c_emb], [prop_emb])[0][0])
            other_prop_sims = cosine_similarity([c_emb], sibling_prop_embs)[0]
            if len(other_prop_sims) > 0:
                max_sib_sim = float(other_prop_sims.max())
                sib_tokens = set().union(*(cls._extract_content_tokens(sib) for sib in sibling_props)) if sibling_props else set()
                exclusive_dist_prop_toks = (distinctive_prop_tokens if distinctive_prop_tokens else prop_tokens) - sib_tokens
                has_exclusive_dist_overlap = bool(c_tokens & exclusive_dist_prop_toks) if exclusive_dist_prop_toks else c_has_overlap
                sib_dist_tokens = sib_tokens - q_tokens - prop_tokens
                has_sib_exclusive_overlap = bool(c_tokens & sib_dist_tokens) if sib_dist_tokens else False
                if not has_exclusive_dist_overlap and (max_sib_sim > c_sim or has_sib_exclusive_overlap):
                    return True
                if not c_has_overlap and max_sib_sim > c_sim + 0.08:
                    return True


        # Cross-Criterion Conceptual Isolation Guard:
        # If candidate has no explicit negation and shares distinctive vocabulary belonging
        # exclusively to another rubric criterion (absent from this criterion),
        # it expresses that other criterion's concept, not a contradiction of this proposition!
        if not is_explicit_neg and all_criteria_descriptions:
            has_other_crit_exclusive = False
            current_crit_toks = cls._extract_content_tokens(criterion_description)
            for other_cname, other_cdesc in all_criteria_descriptions.items():
                if other_cname != criterion_name and other_cdesc and other_cdesc.strip():
                    other_crit_toks = cls._extract_content_tokens(other_cdesc)
                    exclusive_toks = other_crit_toks - current_crit_toks
                    if len(c_tokens & exclusive_toks) >= 1:
                        dist_prop_toks = distinctive_prop_tokens if distinctive_prop_tokens else prop_tokens
                        overlap = c_tokens & dist_prop_toks
                        base_overlap = {re.sub(r'(?:ing|ed|es|s)$', '', t) for t in overlap}
                        if len(base_overlap) < 2:
                            has_other_crit_exclusive = True
                            break
            if has_other_crit_exclusive:
                return True

        # If candidate demonstrates or entails a sibling proposition within the same criterion,
        # it expresses that sibling rubric concept, not a contradiction of this proposition!
        if sibling_props and not is_explicit_neg:
            is_sibling_entailed = False
            for sp in sibling_props:
                sp_toks = cls._extract_content_tokens(sp)
                # Sibling proposition must share content tokens with candidate
                if not (c_tokens & sp_toks):
                    continue
                sp_r = ModelsLoader._nli_cache.get((c_text, sp))
                if sp_r is None:
                    sp_r = cls._predict_nli_batch([(c_text, sp)], known_table_headers)[0]
                if sp_r["entailment"] >= 0.50 and sp_r["entailment"] > sp_r["contradiction"]:
                    is_sibling_entailed = True
                    break
                rev_sp = ModelsLoader._nli_cache.get((sp, c_text))
                if rev_sp is None:
                    rev_sp = cls._predict_nli_batch([(sp, c_text)], known_table_headers)[0]
                if rev_sp["entailment"] >= 0.50 and rev_sp["contradiction"] < 0.25:
                    is_sibling_entailed = True
                    break
            if is_sibling_entailed:
                return True

        # If candidate has moderate forward entailment to prop, it expresses the concept, not contradicts it!
        # (unless the reverse direction shows the forward entailment is an NLI error)
        if c_ent >= 0.35 and not cls._asymmetric_nli_conflict(c_text, prop, c_ent, known_table_headers):
            return True

        # For enumerations/proportional criteria or list of examples:
        # An affirmative sentence providing examples or applications must NEVER be treated as a contradiction!
        # Only explicit negations can contradict an enumeration list.
        if (is_proportional or bool(enum_items)) and not is_explicit_neg:
            return True

        # Bidirectional Scope-Boundary & Motivational Clause Protection:
        # Explanatory sentences starting with 'beyond ', 'unlike ', 'in contrast to '
        # (affirmative main clause before relative clauses) or motivational purpose clauses
        # ('to prevent/avoid/...') never trigger forward or Reverse NLI contradictions.
        if prop_subj is None and c_subj is None and cls._is_scope_boundary_or_motivational(c_text):
            return True

        # Same-Polarity Paraphrase Protection:
        # When prop_subj is None and c_subj is None, if both c_text and prop have zero explicit
        # negation markers, share >= 2 distinctive tokens with cosine_sim >= 0.52, and exhibit
        # no antonym/polarity or conflicting mathematical/asymptotic expressions, treat as paraphrase.
        if prop_subj is None and c_subj is None and cls._is_same_polarity_paraphrase(
            c_text, prop, c_sim, c_tokens, prop_tokens, distinctive_prop_tokens
        ):
            return True

        # Legacy Same-Polarity Guard (handles shared explicit negations with high alignment)
        c_neg_count = len(cls.NEG_MARKER_PATTERN.findall(c_text))
        prop_neg_count = len(cls.NEG_MARKER_PATTERN.findall(prop))
        same_negation_polarity = (c_neg_count == prop_neg_count)
        has_high_alignment = (c_sim is not None and c_sim >= 0.70) or (c_ent >= 0.55)
        has_c_polarity_inversion = bool(cls.POLARITY_INVERSION_PATTERN.search(c_text))
        if same_negation_polarity and has_high_alignment and not has_c_polarity_inversion and c_contra < 0.35:
            return True

        # Entailment Preemption Guard:
        # When a proposition is already strongly entailed by a student statement,
        # do not allow a different sentence in the slice to flag a false contradiction.
        # Lower preemption threshold from 0.68 to 0.56 when entailing sentence has
        # same negation polarity as prop.
        best_entailment = max(best_fwd_ent, ent_score)
        ent_neg_count = len(cls.NEG_MARKER_PATTERN.findall(best_ent_cand)) if best_ent_cand else -1
        ent_same_polarity = (ent_neg_count == prop_neg_count)
        preemption_thresh = 0.56 if ent_same_polarity else 0.68

        if best_entailment >= preemption_thresh and best_ent_cand and (c_text.strip() not in best_ent_cand and best_ent_cand.strip() not in c_text):
            if prop_subj is not None:
                if c_subj is None or c_subj[1].lower() != prop_subj[1].lower() or not is_explicit_neg:
                    return True
            else:
                if not (is_explicit_neg and c_contra >= 0.75 and c_contra > c_ent and c_ent < 0.15):
                    return True

        # Require >= 2 distinctive content-token overlap for affirmative-vs-affirmative prose
        # before evaluating Reverse NLI or flagging contradictions
        is_prop_explicit_neg = bool(re.search(neg_regex, prop))
        target_prop_toks = distinctive_prop_tokens if distinctive_prop_tokens else prop_tokens
        if (
            prop_subj is None
            and c_subj is None
            and not is_explicit_neg
            and not is_prop_explicit_neg
            and len(target_prop_toks) >= 2
            and len(c_tokens & target_prop_toks) < 2
        ):
            return True

        # Strengthen Affirmative-vs-Affirmative Contradiction Guard on Prose Propositions:
        incompat_cue_pattern = r'(?i)\b(?:not|never|no|none|neither|nor|cannot|can\'t|won\'t|don\'t|doesn\'t|didn\'t|isn\'t|aren\'t|wasn\'t|weren\'t|without|impossible|false|incorrect|wrong|invalid|undecidable|uncomputable|intractable|non-regular|non-context-free)\b'
        has_incompat_cue = bool(re.search(incompat_cue_pattern, c_text) or re.search(incompat_cue_pattern, prop))
        if prop_subj is None and c_subj is None and not has_incompat_cue:
            base_overlap = {re.sub(r'(?:ing|ed|es|s)$', '', t) for t in (c_tokens & target_prop_toks)}
            has_sig_overlap = len(base_overlap) >= 2 or (len(base_overlap) >= 1 and len(target_prop_toks) <= 2)
            if not (c_contra >= 0.88 and c_ent < 0.08 and has_sig_overlap):
                return True
        return False

    @classmethod
    def _demonstrated_prop_contradicted(
        cls,
        *,
        c_contra,
        c_ent,
        c_text,
        c_tokens,
        contradictions_found,
        distinctive_prop_tokens,
        is_explicit_neg,
        known_table_headers,
        prop,
        prop_tokens,
    ) -> bool:
        """
        For a proposition the answer demonstrates: only an explicit negation with a strong
        contradiction, or an affirmative misconception with a polarity cue ("only", "never",
        "without", ...) confirmed by NLI in both directions, counts as a contradiction.
        """
        if is_explicit_neg and c_contra >= 0.75 and c_contra > c_ent and c_ent < 0.15:
            rev_nli = cls._predict_nli_batch([(prop, c_text)], known_table_headers)[0]
            if rev_nli["contradiction"] >= 0.35:
                cand = c_text
                contradictions_found.append(
                    f"Student stated '{cand[:80]}...' which contradicts expected concept '{prop}'"
                )
                return True
        # Affirmative misconception check even when is_prop_demonstrated is True:
        rev_nli = cls._predict_nli_batch([(prop, c_text)], known_table_headers)[0]
        if (
            (c_contra >= 0.03 and c_contra > c_ent and rev_nli["contradiction"] >= 0.85 and rev_nli["contradiction"] > rev_nli["entailment"] and rev_nli["entailment"] < 0.15)
            or (c_contra >= 0.48 and c_contra > c_ent and rev_nli["contradiction"] >= 0.45)
        ):
            # Guard A: Conditional / Contrapositive Framing Guard
            has_conditional = bool(re.search(r'(?i)\b(without|unless|absent|if\s+not)\b', c_text))
            dist_prop_toks = distinctive_prop_tokens if distinctive_prop_tokens else prop_tokens
            base_dist_overlap = {re.sub(r'(?:ing|ed|es|s)$', '', t) for t in (c_tokens & dist_prop_toks)}
            is_contrapositive = has_conditional and len(base_dist_overlap) >= 3 and c_contra < 0.35

            # Guard B: Multi-Clause Contrastive Proposition Guard
            contrast_clauses = [cl.strip() for cl in re.split(r'(?i)\b(?:whereas|while|unlike|but)\b', prop) if len(cl.strip()) > 8]
            is_contrast_subclause_entailed = False
            if len(contrast_clauses) >= 2:
                for cl in contrast_clauses:
                    cl_r = ModelsLoader._nli_cache.get((c_text, cl))
                    if cl_r is None:
                        cl_r = cls._predict_nli_batch([(c_text, cl)], known_table_headers)[0]
                    if cl_r["entailment"] >= 0.60 and cl_r["entailment"] > cl_r["contradiction"]:
                        is_contrast_subclause_entailed = True
                        break

            if is_contrapositive or is_contrast_subclause_entailed:
                return False

            has_polarity_inversion = bool(cls._MISCONCEPTION_CUE.search(c_text))
            # A demonstrated concept is only revoked by a sentence with a polarity cue: strong
            # reverse-NLI contradiction alone is not enough, because NLI also reports it for
            # correct paraphrases worded differently (e.g. "Memory-based learning ... uses
            # previously stored training examples" against "MBL stores training examples as
            # feature vectors ..."), which wrongly zeroed fully demonstrated criteria.
            if has_polarity_inversion and not (c_ent >= 0.72):
                cand = c_text
                contradictions_found.append(
                    f"Student stated '{cand[:80]}...' which contradicts expected concept '{prop}'"
                )
                return True
        return False

    @classmethod
    def _undemonstrated_prop_contradicted(
        cls,
        *,
        c_contra,
        c_ent,
        c_text,
        c_tokens,
        contradictions_found,
        distinctive_prop_tokens,
        is_explicit_neg,
        known_table_headers,
        prop,
        prop_tokens,
    ) -> bool:
        """
        For a proposition the answer does not demonstrate: conditional and contrastive
        framings are not contradictions; explicit negations and affirmative misconceptions
        need forward and reverse NLI agreement.
        """
        # Otherwise, proposition was not strongly demonstrated:
        # Guard A: Conditional / Contrapositive Framing Guard
        has_conditional = bool(re.search(r'(?i)\b(without|unless|absent|if\s+not)\b', c_text))
        dist_prop_toks = distinctive_prop_tokens if distinctive_prop_tokens else prop_tokens
        base_dist_overlap = {re.sub(r'(?:ing|ed|es|s)$', '', t) for t in (c_tokens & dist_prop_toks)}
        is_contrapositive = has_conditional and len(base_dist_overlap) >= 3 and c_contra < 0.35

        # Guard B: Multi-Clause Contrastive Proposition Guard
        contrast_clauses = [cl.strip() for cl in re.split(r'(?i)\b(?:whereas|while|unlike|but)\b', prop) if len(cl.strip()) > 8]
        is_contrast_subclause_entailed = False
        if len(contrast_clauses) >= 2:
            for cl in contrast_clauses:
                cl_r = ModelsLoader._nli_cache.get((c_text, cl))
                if cl_r is None:
                    cl_r = cls._predict_nli_batch([(c_text, cl)], known_table_headers)[0]
                if cl_r["entailment"] >= 0.60 and cl_r["entailment"] > cl_r["contradiction"]:
                    is_contrast_subclause_entailed = True
                    break

        if is_contrapositive or is_contrast_subclause_entailed:
            return False
        if is_explicit_neg:
            rev_nli = cls._predict_nli_batch([(prop, c_text)], known_table_headers)[0]
            if (c_contra >= 0.48 and c_contra > c_ent and rev_nli["contradiction"] >= 0.35) or (
                c_contra >= 0.03
                and c_contra > c_ent
                and rev_nli["contradiction"] >= 0.85
                and rev_nli["contradiction"] > rev_nli["entailment"]
                and rev_nli["entailment"] < 0.15
            ):
                cand = c_text
                contradictions_found.append(
                    f"Student stated '{cand[:80]}...' which contradicts expected concept '{prop}'"
                )
                return True
        else:
            # Affirmative misconception:
            # Verified by Reverse NLI so partial elaborations (e.g. Student A on MBL with rev_nli < 0.30)
            # are not falsely penalized as contradictions
            rev_nli = cls._predict_nli_batch([(prop, c_text)], known_table_headers)[0]
            has_polarity_inversion = bool(re.search(
                r'(?i)\b(only|never|cannot|can\'t|without|always|exclusively|ignore|reject|pull[\s-]+power|unplug)\b',
                c_text
            ))
            is_rev_contra = (
                c_contra >= 0.10
                and c_contra > c_ent
                and rev_nli["contradiction"] >= 0.85
                and rev_nli["contradiction"] > rev_nli["entailment"]
                and rev_nli["entailment"] < 0.15
            )
            is_fwd_contra = (
                c_contra >= 0.85
                and c_contra > c_ent
                and c_ent < 0.15
                and (rev_nli["contradiction"] >= 0.35 or has_polarity_inversion)
            )

            if is_rev_contra or is_fwd_contra:
                # Rule 2C: If forward NLI is strongly entailed without polarity inversion,
                # do not flag as contradiction
                if c_ent >= 0.62 and not has_polarity_inversion and c_contra < 0.25:
                    return False
                if c_ent >= 0.72 and not has_polarity_inversion:
                    return False
                cand = c_text
                contradictions_found.append(
                    f"Student stated '{cand[:80]}...' which contradicts expected concept '{prop}'"
                )
                return True
        return False
