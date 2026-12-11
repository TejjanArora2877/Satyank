"""
Checking one expected proposition against the answer: forward, model-answer and
reverse entailment and citation support (the contradiction checks are in contradictions.py).

Part of GradingEngine (see engine.py); methods are called through cls.
"""
from sklearn.metrics.pairwise import cosine_similarity

from backend.app.services.models_loader import ModelsLoader


class PropositionCheckMixin:
    @classmethod
    def _evaluate_proposition(
        cls,
        *,
        meta,
        all_criteria_descriptions,
        cand_embs,
        candidate_windows,
        cite_snippets,
        cite_tokens,
        contradictions_found,
        criterion_description,
        criterion_name,
        demonstrated_props,
        enum_items,
        is_proportional,
        known_table_headers,
        matched_excerpt_windows,
        missing_concepts,
        model_aligned_only_props,
        num_sentences,
        precomputed_cite_embs,
        present_concepts,
        prop_max_rev_contra,
        prop_mult_map,
        proposition_multipliers,
        q_tokens,
        student_sentences,
        student_text,
    ) -> None:
        """
        Checks one expected proposition against the answer: candidate entailment, the
        auxiliary model-answer and reverse entailment checks, contradiction checks,
        deterministic scoring and citation evidence. Records the outcome in the given
        collections (demonstrated, present, missing and contradicted concepts, credit
        multipliers, matched excerpt windows), which are updated in place.
        """
        prop = meta["prop"]
        prop_subj = meta.get("prop_subj")
        prop_emb = meta["prop_emb"]
        sims = meta["sims"]
        best_idx = meta["best_idx"]
        best_sim = meta["best_sim"]
        best_cand = meta["best_cand"]
        synth_cand = meta.get("synth_cand")
        synth_sim = meta.get("synth_sim", 0.0)
        has_table_attr_conflict = meta.get("has_table_attr_conflict", False)
        prop_other_embs = meta["prop_other_embs"]
        sibling_prop_embs = meta.get("sibling_prop_embs")
        sibling_props = meta.get("sibling_props", [])
        prop_tokens = meta["prop_tokens"]
        distinctive_prop_tokens = meta["distinctive_prop_tokens"]
        aligned_model_props = meta["aligned_model_props"]
        augmented_distinctive_tokens = meta["augmented_distinctive_tokens"]
        distinctive_overlap = meta["distinctive_overlap"]
        distinctive_ratio = meta["distinctive_ratio"]
        candidate_indices = meta["candidate_indices"]
        mp_indices_dict = meta["mp_indices_dict"]
        unique_contra_candidates = meta["unique_contra_candidates"]

        (
            best_direct_fwd_ent,
            best_ent_cand,
            best_ent_cand_idx,
            best_ent_sim,
            best_fwd_ent,
            cand_prop_nli,
        ) = cls._forward_entailment(
            best_cand=best_cand,
            best_idx=best_idx,
            best_sim=best_sim,
            candidate_indices=candidate_indices,
            candidate_windows=candidate_windows,
            known_table_headers=known_table_headers,
            prop=prop,
            prop_subj=prop_subj,
            sims=sims,
            synth_cand=synth_cand,
            synth_sim=synth_sim,
        )

        (
            best_ent_cand,
            best_ent_cand_idx,
            best_ent_sim,
            best_fwd_ent,
        ) = cls._model_answer_entailment(
            aligned_model_props=aligned_model_props,
            augmented_distinctive_tokens=augmented_distinctive_tokens,
            best_direct_fwd_ent=best_direct_fwd_ent,
            best_ent_cand=best_ent_cand,
            best_ent_cand_idx=best_ent_cand_idx,
            best_ent_sim=best_ent_sim,
            best_fwd_ent=best_fwd_ent,
            cand_prop_nli=cand_prop_nli,
            candidate_indices=candidate_indices,
            candidate_windows=candidate_windows,
            contradictions_found=contradictions_found,
            distinctive_prop_tokens=distinctive_prop_tokens,
            has_table_attr_conflict=has_table_attr_conflict,
            known_table_headers=known_table_headers,
            model_aligned_only_props=model_aligned_only_props,
            mp_indices_dict=mp_indices_dict,
            num_sentences=num_sentences,
            prop=prop,
            prop_subj=prop_subj,
            prop_tokens=prop_tokens,
            q_tokens=q_tokens,
            sims=sims,
            synth_cand=synth_cand,
            synth_sim=synth_sim,
            unique_contra_candidates=unique_contra_candidates,
        )

        ent_score = best_fwd_ent

        (
            best_ent_cand,
            best_ent_sim,
            ent_score,
        ) = cls._reverse_entailment(
            best_ent_cand=best_ent_cand,
            best_ent_sim=best_ent_sim,
            cand_prop_nli=cand_prop_nli,
            candidate_windows=candidate_windows,
            ent_score=ent_score,
            is_proportional=is_proportional,
            known_table_headers=known_table_headers,
            prop=prop,
            sims=sims,
            synth_cand=synth_cand,
            synth_sim=synth_sim,
        )

        # 3. Deterministic proposition scoring: concepts require genuine semantic entailment
        # High-entailment credit is ONLY awarded if conceptually grounded
        # A single sentence about another named variant ("Newton's Second Law ..." for a
        # Third Law criterion) does not demonstrate this proposition, whatever NLI says
        if cls._other_variant_sentence(best_ent_cand, prop, criterion_name):
            ent_score = 0.0
            best_fwd_ent = 0.0
        is_concept_grounded = bool(
            (best_ent_cand and cls._is_conceptually_related(best_ent_cand, prop, best_ent_sim, augmented_distinctive_tokens, prop_tokens))
            or (best_cand and cls._is_conceptually_related(best_cand, prop, best_sim, augmented_distinctive_tokens, prop_tokens))
            or (best_sim >= 0.68)
            or (best_sim >= 0.45 and distinctive_ratio >= 0.40 and bool(distinctive_overlap))
        )

        # 2. Contradiction check: unmask contradictions across candidate windows (both negated and affirmative misconceptions)
        is_contradiction = False
        is_prop_demonstrated = False
        cand = ""

        (
            best_ent_cand,
            cand,
            ent_score,
            is_concept_grounded,
            is_contradiction,
            is_prop_demonstrated,
        ) = cls._table_attribute_conflict(
            best_ent_cand=best_ent_cand,
            cand=cand,
            contradictions_found=contradictions_found,
            ent_score=ent_score,
            is_concept_grounded=is_concept_grounded,
            is_contradiction=is_contradiction,
            is_prop_demonstrated=is_prop_demonstrated,
            known_table_headers=known_table_headers,
            model_aligned_only_props=model_aligned_only_props,
            prop=prop,
            prop_subj=prop_subj,
            student_sentences=student_sentences,
        )

        (
            cand,
            is_contradiction,
            is_prop_demonstrated,
        ) = cls._affirmative_inversion_check(
            best_cand=best_cand,
            best_ent_cand=best_ent_cand,
            best_ent_cand_idx=best_ent_cand_idx,
            best_ent_sim=best_ent_sim,
            best_fwd_ent=best_fwd_ent,
            cand=cand,
            cand_prop_nli=cand_prop_nli,
            criterion_name=criterion_name,
            contradictions_found=contradictions_found,
            distinctive_prop_tokens=distinctive_prop_tokens,
            ent_score=ent_score,
            is_concept_grounded=is_concept_grounded,
            is_contradiction=is_contradiction,
            is_prop_demonstrated=is_prop_demonstrated,
            known_table_headers=known_table_headers,
            num_sentences=num_sentences,
            prop=prop,
            prop_max_rev_contra=prop_max_rev_contra,
            prop_subj=prop_subj,
            prop_tokens=prop_tokens,
            q_tokens=q_tokens,
            sibling_props=sibling_props,
        )
        (
            cand,
            is_contradiction,
        ) = cls._negated_candidate_contradiction(
            all_criteria_descriptions=all_criteria_descriptions,
            best_ent_cand=best_ent_cand,
            best_fwd_ent=best_fwd_ent,
            cand=cand,
            cand_embs=cand_embs,
            contradictions_found=contradictions_found,
            criterion_description=criterion_description,
            criterion_name=criterion_name,
            distinctive_prop_tokens=distinctive_prop_tokens,
            ent_score=ent_score,
            enum_items=enum_items,
            is_contradiction=is_contradiction,
            is_prop_demonstrated=is_prop_demonstrated,
            is_proportional=is_proportional,
            known_table_headers=known_table_headers,
            model_aligned_only_props=model_aligned_only_props,
            num_sentences=num_sentences,
            prop=prop,
            prop_emb=prop_emb,
            prop_max_rev_contra=prop_max_rev_contra,
            prop_subj=prop_subj,
            prop_tokens=prop_tokens,
            q_tokens=q_tokens,
            sibling_prop_embs=sibling_prop_embs,
            sibling_props=sibling_props,
            sims=sims,
            unique_contra_candidates=unique_contra_candidates,
        )


        has_citation_verification = cls._citation_support(
            augmented_distinctive_tokens=augmented_distinctive_tokens,
            best_cand=best_cand,
            best_ent_cand=best_ent_cand,
            cite_snippets=cite_snippets,
            cite_tokens=cite_tokens,
            ent_score=ent_score,
            is_concept_grounded=is_concept_grounded,
            is_contradiction=is_contradiction,
            precomputed_cite_embs=precomputed_cite_embs,
            prop_tokens=prop_tokens,
            student_text=student_text,
        )

        if is_contradiction:
            p_mult = 0.0
        else:
            paraphrase_eligible = False
            if is_concept_grounded and ent_score < 0.20:
                best_cand_subj = cls._extract_linearized_subject(best_cand, known_table_headers) if best_cand else None
                paraphrase_eligible = bool(
                    prop_subj is None
                    and best_cand_subj is None
                    and best_sim >= 0.70
                    and distinctive_ratio >= 0.55
                    and best_cand
                    and cls._is_same_polarity_paraphrase(
                        best_cand, prop, best_sim,
                        cls._extract_content_tokens(best_cand),
                        prop_tokens, distinctive_prop_tokens
                    )
                )
            p_mult = cls._proposition_credit(
                ent_score=ent_score, best_sim=best_sim, distinctive_ratio=distinctive_ratio,
                has_citation_verification=has_citation_verification,
                paraphrase_eligible=paraphrase_eligible, is_concept_grounded=is_concept_grounded,
            )

        if is_contradiction:
            missing_concepts.append(prop)
            if cand:
                matched_excerpt_windows.append(cand)
        elif p_mult >= 0.50:
            present_concepts.append(prop)
            cand_to_save = best_ent_cand or best_cand
            if cand_to_save:
                matched_excerpt_windows.append(cand_to_save)
        else:
            missing_concepts.append(prop)

        prop_mult_map[prop] = p_mult
        if p_mult >= 0.50:
            demonstrated_props.add(prop)
        proposition_multipliers.append(p_mult)

    @classmethod
    def _similarity_band_credit(cls, ent_score: float, best_sim: float, distinctive_ratio: float,
                                has_citation_verification: bool) -> float:
        """Credit for moderate entailment backed by similarity (the 0.20-0.55 band)."""
        if best_sim >= 0.80 or (best_sim >= 0.50 and distinctive_ratio >= 0.45):
            if has_citation_verification:
                return 1.0
            fuzzy = cls._fuzzy_similarity_multiplier(best_sim, 0.50, 0.85)
            return min(1.0, 0.50 + 0.50 * max(ent_score, fuzzy, distinctive_ratio))
        return 0.0

    @classmethod
    def _proposition_credit(
        cls,
        ent_score: float,
        best_sim: float,
        distinctive_ratio: float,
        has_citation_verification: bool,
        paraphrase_eligible: bool,
        is_concept_grounded: bool = True,
    ) -> float:
        """
        Credit multiplier for a non-contradicted proposition. For fixed similarity evidence it never
        decreases as entailment rises: the 0.55-0.65 band gets at least the similarity-band credit, and the
        low-entailment paraphrase credit is capped at what an entailment of 0.20 would earn.
        """
        if not is_concept_grounded:
            return 0.0
        if ent_score >= 0.55:
            if ent_score >= 0.65 or has_citation_verification:
                return 1.0
            return max(ent_score, cls._similarity_band_credit(ent_score, best_sim, distinctive_ratio, False))
        if ent_score >= 0.20:
            return cls._similarity_band_credit(ent_score, best_sim, distinctive_ratio, has_citation_verification)
        if paraphrase_eligible:
            cap = cls._similarity_band_credit(0.20, best_sim, distinctive_ratio, has_citation_verification)
            return min(max(0.65, cls._fuzzy_similarity_multiplier(best_sim, 0.45, 0.80)), cap)
        if best_sim >= 0.85 and distinctive_ratio >= 0.75:
            return 0.50 if has_citation_verification else 0.25
        return 0.0

    @classmethod
    def _forward_entailment(
        cls,
        *,
        best_cand,
        best_idx,
        best_sim,
        candidate_indices,
        candidate_windows,
        known_table_headers,
        prop,
        prop_subj,
        sims,
        synth_cand,
        synth_sim,
    ):
        """
        Forward entailment of the proposition by each candidate window (batched) and by the
        synthesised candidate: the best entailing candidate and the strongest entailment.

        Returns best_direct_fwd_ent, best_ent_cand, best_ent_cand_idx, best_ent_sim, best_fwd_ent, cand_prop_nli.
        """
        # 1. Candidate entailment check for technical paraphrases (batched across candidate windows)
        fwd_pairs = [(candidate_windows[i], prop) for i in candidate_indices]
        fwd_results = cls._predict_nli_batch(fwd_pairs, known_table_headers) if fwd_pairs else []
        cand_prop_nli = {idx: res for idx, res in zip(candidate_indices, fwd_results)}
        best_ent_cand = best_cand
        best_ent_sim = best_sim
        best_ent_cand_idx = best_idx
        valid_fwd_ents = []
        best_fwd_ent = 0.0
        for cand_i, r in zip(candidate_indices, fwd_results):
            cand_subj = cls._extract_linearized_subject(candidate_windows[cand_i], known_table_headers)
            if prop_subj is not None and cand_subj is not None and prop_subj[1].lower() != cand_subj[1].lower():
                if prop_subj[1].lower() not in candidate_windows[cand_i].lower():
                    continue
            c_contra = r["contradiction"]
            c_ent = r["entailment"]
            is_invalid_ent = (c_ent < 0.40) and ((c_contra >= 0.70 and c_contra > c_ent) or (c_contra >= 0.60 and c_contra > c_ent and c_ent < 0.30))
            if not is_invalid_ent:
                valid_fwd_ents.append(c_ent)
                if c_ent > best_fwd_ent:
                    best_fwd_ent = c_ent
                    best_ent_cand = candidate_windows[cand_i]
                    best_ent_sim = float(sims[cand_i])
                    best_ent_cand_idx = cand_i

        if synth_cand is not None:
            r_synth = ModelsLoader._nli_cache.get((synth_cand, prop))
            if r_synth is None:
                r_synth = cls._predict_nli_batch([(synth_cand, prop)], known_table_headers)[0]
            sc_contra = r_synth["contradiction"]
            sc_ent = r_synth["entailment"]
            sc_invalid = (sc_ent < 0.40) and ((sc_contra >= 0.70 and sc_contra > sc_ent) or (sc_contra >= 0.60 and sc_contra > sc_ent and sc_ent < 0.30))
            if not sc_invalid:
                valid_fwd_ents.append(sc_ent)
                if sc_ent > best_fwd_ent:
                    best_fwd_ent = sc_ent
                    best_ent_cand = synth_cand
                    best_ent_sim = synth_sim
                    best_ent_cand_idx = None

        best_direct_fwd_ent = best_fwd_ent
        return (
            best_direct_fwd_ent,
            best_ent_cand,
            best_ent_cand_idx,
            best_ent_sim,
            best_fwd_ent,
            cand_prop_nli,
        )

    @classmethod
    def _model_answer_entailment(
        cls,
        *,
        aligned_model_props,
        augmented_distinctive_tokens,
        best_direct_fwd_ent,
        best_ent_cand,
        best_ent_cand_idx,
        best_ent_sim,
        best_fwd_ent,
        cand_prop_nli,
        candidate_indices,
        candidate_windows,
        contradictions_found,
        distinctive_prop_tokens,
        has_table_attr_conflict,
        known_table_headers,
        model_aligned_only_props,
        mp_indices_dict,
        num_sentences,
        prop,
        prop_subj,
        prop_tokens,
        q_tokens,
        sims,
        synth_cand,
        synth_sim,
        unique_contra_candidates,
    ):
        """
        Auxiliary entailment through the model answer's own explanations of this proposition
        (skipped on a table-attribute conflict; a candidate that contradicts the proposition
        directly does not count). A proposition reaching 0.55 only this way is recorded in
        model_aligned_only_props.

        Returns best_ent_cand, best_ent_cand_idx, best_ent_sim, best_fwd_ent.
        """
        # Auxiliary model answer proposition entailment check:
        # Rewards student answers using teacher's model-answer specific explanations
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
                            is_table_ok = cls._same_entity_table_attrs_consistent(
                                prop, prop_subj, candidate_windows[cand_i], known_table_headers
                            )
                            if not is_paraphrase_ok and not is_table_ok:
                                has_prop_contra = True
                                break
            if not has_prop_contra:
                for c_idx_u, c_text in unique_contra_candidates:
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
                            is_table_ok = cls._same_entity_table_attrs_consistent(
                                prop, prop_subj, c_text, known_table_headers
                            )
                            if not is_paraphrase_ok and not is_table_ok:
                                has_prop_contra = True
                                break

            if not has_prop_contra and not any(prop in msg for msg in contradictions_found):
                for mp, _, _ in aligned_model_props:
                    mp_indices = mp_indices_dict.get(mp, [])
                    mp_pairs = [(candidate_windows[i], mp) for i in mp_indices]
                    mp_results = cls._predict_nli_batch(mp_pairs, known_table_headers) if mp_pairs else []
                    for cand_i, r in zip(mp_indices, mp_results):
                        cand_subj = cls._extract_linearized_subject(candidate_windows[cand_i], known_table_headers)
                        if prop_subj is not None and cand_subj is not None and prop_subj[1].lower() != cand_subj[1].lower():
                            if prop_subj[1].lower() not in candidate_windows[cand_i].lower():
                                continue
                        c_contra = r["contradiction"]
                        c_ent = r["entailment"]
                        is_invalid_ent = (c_ent < 0.40) and ((c_contra >= 0.70 and c_contra > c_ent) or (c_contra >= 0.60 and c_contra > c_ent and c_ent < 0.30))

                        # Verify against main proposition: candidate must not explicitly contradict the main proposition
                        direct_r = cand_prop_nli.get(cand_i)
                        if direct_r is None:
                            direct_r = cls._predict_nli_batch([(candidate_windows[cand_i], prop)], known_table_headers)[0]
                            cand_prop_nli[cand_i] = direct_r
                        is_direct_prop_contra = bool(
                            direct_r and (
                                (direct_r["contradiction"] >= 0.35 and direct_r["contradiction"] > direct_r["entailment"])
                                or (direct_r["contradiction"] > direct_r["entailment"] and direct_r["entailment"] < 0.20)
                            )
                        ) and not cls._same_entity_table_attrs_consistent(
                            prop, prop_subj, candidate_windows[cand_i], known_table_headers
                        )

                        if not is_invalid_ent and not is_direct_prop_contra:
                            cand_to_prop_sim = float(sims[cand_i])
                            if cand_to_prop_sim >= 0.35 or cls._is_conceptually_related(candidate_windows[cand_i], prop, cand_to_prop_sim, augmented_distinctive_tokens, prop_tokens):
                                if c_ent > best_fwd_ent:
                                    best_fwd_ent = c_ent
                                    best_ent_cand = candidate_windows[cand_i]
                                    best_ent_sim = cand_to_prop_sim
                                    best_ent_cand_idx = cand_i

                    if synth_cand is not None:
                        r_sm = ModelsLoader._nli_cache.get((synth_cand, mp))
                        if r_sm is None:
                            r_sm = cls._predict_nli_batch([(synth_cand, mp)], known_table_headers)[0]
                        sc_contra = r_sm["contradiction"]
                        sc_ent = r_sm["entailment"]
                        is_invalid_ent = (sc_ent < 0.40) and ((sc_contra >= 0.70 and sc_contra > sc_ent) or (sc_contra >= 0.60 and sc_contra > sc_ent and sc_ent < 0.30))
                        direct_sr = ModelsLoader._nli_cache.get((synth_cand, prop))
                        if direct_sr is None:
                            direct_sr = cls._predict_nli_batch([(synth_cand, prop)], known_table_headers)[0]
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
                                    best_ent_cand_idx = None

        if best_fwd_ent > best_direct_fwd_ent and best_fwd_ent >= 0.55 and best_direct_fwd_ent < 0.55:
            model_aligned_only_props.add(prop)
        return (
            best_ent_cand,
            best_ent_cand_idx,
            best_ent_sim,
            best_fwd_ent,
        )

    @classmethod
    def _reverse_entailment(
        cls,
        *,
        best_ent_cand,
        best_ent_sim,
        cand_prop_nli,
        candidate_windows,
        ent_score,
        is_proportional,
        known_table_headers,
        prop,
        sims,
        synth_cand,
        synth_sim,
    ):
        """
        Reverse entailment for complex paraphrases, used when forward entailment is below 0.65.

        Returns best_ent_cand, best_ent_sim, ent_score.
        """
        # Reverse entailment check for complex paraphrases (skipped if forward entailment already >= 0.65)
        if not is_proportional and ent_score < 0.65:
            rev_indices = [i for i, cand in enumerate(candidate_windows) if sims[i] >= 0.50]
            rev_indices = sorted(rev_indices, key=lambda idx: sims[idx], reverse=True)[:5]
            if rev_indices:
                rev_pairs = [(prop, candidate_windows[i]) for i in rev_indices]
                rev_results = cls._predict_nli_batch(rev_pairs, known_table_headers)
                for r_idx, r in zip(rev_indices, rev_results):
                    if r["entailment"] >= 0.70 and r["contradiction"] < 0.30:
                        cand_fwd = cand_prop_nli.get(r_idx)
                        if cand_fwd and (cand_fwd["contradiction"] >= 0.15 and cand_fwd["contradiction"] > cand_fwd["entailment"]):
                            continue
                        rev_ent = r["entailment"] * 0.90
                        if rev_ent > ent_score:
                            ent_score = rev_ent
                            best_ent_cand = candidate_windows[r_idx]
                            best_ent_sim = float(sims[r_idx])
            if synth_cand is not None and synth_sim >= 0.50:
                r_sr = ModelsLoader._nli_cache.get((prop, synth_cand))
                if r_sr is None:
                    r_sr = cls._predict_nli_batch([(prop, synth_cand)], known_table_headers)[0]
                if r_sr["entailment"] >= 0.70 and r_sr["contradiction"] < 0.30:
                    cand_fwd = ModelsLoader._nli_cache.get((synth_cand, prop))
                    if not (cand_fwd and cand_fwd["contradiction"] >= 0.15 and cand_fwd["contradiction"] > cand_fwd["entailment"]):
                        rev_ent = r_sr["entailment"] * 0.90
                        if rev_ent > ent_score:
                            ent_score = rev_ent
                            best_ent_cand = synth_cand
                            best_ent_sim = synth_sim
        return (
            best_ent_cand,
            best_ent_sim,
            ent_score,
        )

    @classmethod
    def _citation_support(
        cls,
        *,
        augmented_distinctive_tokens,
        best_cand,
        best_ent_cand,
        cite_snippets,
        cite_tokens,
        ent_score,
        is_concept_grounded,
        is_contradiction,
        precomputed_cite_embs,
        prop_tokens,
        student_text,
    ):
        """
        Whether retrieved textbook citations support the proposition, lexically and semantically.

        Returns has_citation_verification.
        """
        # 4. Citation evidence verification: check lexical and semantic support from retrieved textbook citations
        has_citation_verification = False
        if (
            precomputed_cite_embs is not None
            and len(cite_snippets) > 0
            and is_concept_grounded
            and not is_contradiction
            and ent_score >= 0.35
        ):
            eval_cand_text = best_ent_cand or best_cand or student_text
            cand_tokens = cls._extract_content_tokens(eval_cand_text)
            cite_distinctive_tokens = cite_tokens & (augmented_distinctive_tokens if augmented_distinctive_tokens else prop_tokens)
            cite_token_overlap = cand_tokens & cite_distinctive_tokens

            cand_emb_single = ModelsLoader.encode_texts([eval_cand_text])[0]
            cite_sims = cosine_similarity([cand_emb_single], precomputed_cite_embs)[0]
            max_cite_sim = float(cite_sims.max()) if len(cite_sims) > 0 else 0.0

            if max_cite_sim >= 0.55 and len(cite_token_overlap) >= 2:
                has_citation_verification = True
        return has_citation_verification
