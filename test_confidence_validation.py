"""
Confidence validation harness for EOB opportunity detection.

Run:
    python test_confidence_validation.py

This script evaluates current analyzer behavior against labeled cases and prints
accuracy, precision, recall, and F1.
"""

from __future__ import annotations

import argparse
from datetime import date
from typing import List, Dict, Any

from app import schemas
from app.services.eob_analyzer import _identify_savings_opportunities


def make_line_item(
    service_description: str,
    billed_amount: float,
    status: str = "paid",
    service_date: date | None = None,
    reason_code: str | None = None,
    cpt_code: str | None = None,
    modifier: str | None = None,
) -> schemas.LineItem:
    return schemas.LineItem(
        service_date=service_date,
        provider_name="Test Provider",
        service_description=service_description,
        cpt_code=cpt_code,
        modifier=modifier,
        billed_amount=billed_amount,
        allowed_amount=billed_amount,
        patient_responsibility=max(0.0, billed_amount * 0.2),
        insurance_paid=max(0.0, billed_amount * 0.8),
        status=status,
        reason_code=reason_code,
        notes=None,
    )


def make_claim(
    claim_id: str,
    visit_date: date,
    in_network: bool | None,
    line_items: List[schemas.LineItem],
    provider_name: str = "Test Facility",
    network_status: str | None = None,
    network_confidence: str | None = None,
) -> schemas.ClaimGroup:
    total_billed = round(sum(item.billed_amount for item in line_items), 2)
    total_allowed = round(sum(item.allowed_amount for item in line_items), 2)
    total_patient = round(sum(item.patient_responsibility for item in line_items), 2)
    total_ins_paid = round(sum(item.insurance_paid for item in line_items), 2)

    resolved_network_status = network_status
    if resolved_network_status is None:
        if in_network is True:
            resolved_network_status = "in_network"
        elif in_network is False:
            resolved_network_status = "out_of_network"
        else:
            resolved_network_status = "unknown"

    resolved_network_confidence = network_confidence
    if resolved_network_confidence is None:
        resolved_network_confidence = "high" if resolved_network_status != "unknown" else "low"

    return schemas.ClaimGroup(
        claim_id=claim_id,
        visit_date=visit_date,
        provider_name=provider_name,
        provider_npi="0000000000",
        facility_name=provider_name,
        line_items=line_items,
        in_network=in_network,
        network_status=resolved_network_status,
        network_confidence=resolved_network_confidence,
        network_evidence=["validation_harness"],
        network_missing_data_points=[] if resolved_network_status != "unknown" else ["explicit payer network marker"],
        total_billed=total_billed,
        total_allowed=total_allowed,
        total_paid_by_insurance=total_ins_paid,
        total_patient_responsibility=total_patient,
    )


TEST_CASES: List[Dict[str, Any]] = [
    {
        "name": "Duplicate service same visit date",
        "expected_flag": True,
        "claims": [
            make_claim(
                claim_id="CLM-001",
                visit_date=date(2024, 1, 15),
                in_network=True,
                provider_name="Acme Hospital",
                line_items=[make_line_item("ER Visit", 500.0)],
            ),
            make_claim(
                claim_id="CLM-002",
                visit_date=date(2024, 1, 15),
                in_network=True,
                provider_name="Acme Hospital",
                line_items=[make_line_item("ER Visit", 500.0)],
            ),
        ],
        "notes": "Should trigger duplicate billing_error rule.",
    },
    {
        "name": "Out-of-network high responsibility",
        "expected_flag": True,
        "claims": [
            make_claim(
                claim_id="CLM-003",
                visit_date=date(2024, 2, 1),
                in_network=False,
                provider_name="OON Lab",
                network_status="out_of_network",
                network_confidence="high",
                line_items=[make_line_item("Lab Panel", 800.0)],
            )
        ],
        "notes": "Should trigger out_of_network rule.",
    },
    {
        "name": "Unknown network should not trigger OON",
        "expected_flag": False,
        "claims": [
            make_claim(
                claim_id="CLM-003B",
                visit_date=date(2024, 2, 2),
                in_network=None,
                provider_name="Unclear Network Lab",
                network_status="unknown",
                network_confidence="low",
                line_items=[make_line_item("Lab Panel", 850.0)],
            )
        ],
        "notes": "Safety guard should avoid out_of_network opportunity when network status is unknown.",
    },
    {
        "name": "Denied high-dollar line item",
        "expected_flag": True,
        "claims": [
            make_claim(
                claim_id="CLM-004",
                visit_date=date(2024, 2, 5),
                in_network=True,
                provider_name="Imaging Center",
                line_items=[make_line_item("MRI", 1200.0, status="denied")],
            )
        ],
        "notes": "Should trigger appeal rule.",
    },
    {
        "name": "Clean in-network routine claim",
        "expected_flag": False,
        "claims": [
            make_claim(
                claim_id="CLM-005",
                visit_date=date(2024, 2, 10),
                in_network=True,
                provider_name="Primary Care",
                line_items=[make_line_item("Preventive Visit", 100.0)],
            )
        ],
        "notes": "No rule should fire.",
    },
    {
        "name": "Different service descriptions same day",
        "expected_flag": False,
        "claims": [
            make_claim(
                claim_id="CLM-006",
                visit_date=date(2024, 2, 20),
                in_network=True,
                provider_name="City Clinic",
                line_items=[make_line_item("Office Visit", 250.0)],
            ),
            make_claim(
                claim_id="CLM-007",
                visit_date=date(2024, 2, 20),
                in_network=True,
                provider_name="City Clinic",
                line_items=[make_line_item("Lab Draw", 250.0)],
            ),
        ],
        "notes": "No duplicate because service descriptions differ.",
    },
    {
        "name": "Denied low-dollar line item",
        "expected_flag": False,
        "claims": [
            make_claim(
                claim_id="CLM-008",
                visit_date=date(2024, 3, 1),
                in_network=True,
                provider_name="Pharmacy",
                line_items=[make_line_item("Medication", 45.0, status="denied")],
            )
        ],
        "notes": "Denial amount <= 100 should not trigger appeal opportunity.",
    },
    # ------------------------------------------------------------------
    # CARC reason code analysis rule
    # ------------------------------------------------------------------
    {
        "name": "CARC CO-16 missing info denial",
        "expected_flag": True,
        "claims": [
            make_claim(
                claim_id="CLM-009",
                visit_date=date(2024, 4, 1),
                in_network=True,
                provider_name="City Radiology",
                line_items=[
                    schemas.LineItem(
                        service_date=date(2024, 4, 1),
                        provider_name="City Radiology",
                        service_description="MRI Brain Without Contrast",
                        billed_amount=1800.0,
                        allowed_amount=900.0,
                        patient_responsibility=450.0,
                        insurance_paid=450.0,
                        status="denied",
                        reason_code="CO-16",
                    )
                ],
            )
        ],
        "notes": "CO-16 denied line should trigger reason_code_analysis rule.",
    },
    {
        "name": "CARC CO-45 contractual adjustment — informational only",
        "expected_flag": False,
        "claims": [
            make_claim(
                claim_id="CLM-010",
                visit_date=date(2024, 4, 2),
                in_network=True,
                provider_name="In-Network Clinic",
                line_items=[
                    schemas.LineItem(
                        service_date=date(2024, 4, 2),
                        provider_name="In-Network Clinic",
                        service_description="Office Visit",
                        billed_amount=300.0,
                        allowed_amount=120.0,
                        patient_responsibility=30.0,
                        insurance_paid=90.0,
                        status="partial",
                        reason_code="CO-45",
                    )
                ],
            )
        ],
        "notes": "CO-45 is a normal contractual write-off — no actionable opportunity.",
    },
    # ------------------------------------------------------------------
    # Upcoding signal rule
    # ------------------------------------------------------------------
    {
        "name": "Upcoding signal — billed 4x allowed",
        "expected_flag": True,
        "claims": [
            make_claim(
                claim_id="CLM-011",
                visit_date=date(2024, 4, 5),
                in_network=True,
                provider_name="Surgical Center",
                line_items=[
                    schemas.LineItem(
                        service_date=date(2024, 4, 5),
                        provider_name="Surgical Center",
                        service_description="Laparoscopic Procedure",
                        billed_amount=4000.0,
                        allowed_amount=800.0,
                        patient_responsibility=200.0,
                        insurance_paid=600.0,
                        status="partial",
                        reason_code=None,
                    )
                ],
            )
        ],
        "notes": "Billed/allowed ratio of 5x should trigger upcoding_signal rule.",
    },
    {
        "name": "Upcoding signal — ratio below threshold",
        "expected_flag": False,
        "claims": [
            make_claim(
                claim_id="CLM-012",
                visit_date=date(2024, 4, 6),
                in_network=True,
                provider_name="Family Practice",
                line_items=[
                    schemas.LineItem(
                        service_date=date(2024, 4, 6),
                        provider_name="Family Practice",
                        service_description="Office Visit",
                        billed_amount=500.0,
                        allowed_amount=250.0,
                        patient_responsibility=62.0,
                        insurance_paid=188.0,
                        status="paid",
                        reason_code=None,
                    )
                ],
            )
        ],
        "notes": "2x ratio is within normal range — upcoding rule should not fire.",
    },
    # ------------------------------------------------------------------
    # No Surprises Act rule
    # ------------------------------------------------------------------
    {
        "name": "NSA — out-of-network emergency room visit",
        "expected_flag": True,
        "claims": [
            make_claim(
                claim_id="CLM-013",
                visit_date=date(2024, 4, 10),
                in_network=False,
                provider_name="Metro Emergency Room",
                network_status="out_of_network",
                network_confidence="high",
                line_items=[
                    schemas.LineItem(
                        service_date=date(2024, 4, 10),
                        provider_name="Metro Emergency Room",
                        service_description="Emergency Room Visit — Level 5",
                        billed_amount=6000.0,
                        allowed_amount=1200.0,
                        patient_responsibility=800.0,
                        insurance_paid=400.0,
                        status="partial",
                        reason_code=None,
                    )
                ],
            )
        ],
        "notes": "OON + 'emergency room' keyword + high patient responsibility should trigger NSA rule.",
    },
    {
        "name": "NSA — out-of-network non-emergency scheduled visit",
        "expected_flag": False,
        "claims": [
            make_claim(
                claim_id="CLM-014",
                visit_date=date(2024, 4, 11),
                in_network=False,
                provider_name="OON Dermatologist",
                network_status="out_of_network",
                network_confidence="high",
                line_items=[
                    schemas.LineItem(
                        service_date=date(2024, 4, 11),
                        provider_name="OON Dermatologist",
                        service_description="Routine Skin Check",
                        billed_amount=400.0,
                        allowed_amount=100.0,
                        patient_responsibility=100.0,
                        insurance_paid=0.0,
                        status="denied",
                        reason_code="CO-50",
                    )
                ],
            )
        ],
        "notes": "OON non-emergency visit should not trigger NSA rule (no emergency keywords). CO-50 reason_code_analysis will fire, so we check type not total.",
        "expected_types_absent": ["balance_billing"],
    },
    # ------------------------------------------------------------------
    # Deductible accumulator rule
    # ------------------------------------------------------------------
    {
        "name": "Deductible fully met — PR-1 charge applied",
        "expected_flag": True,
        "user_profile": schemas.UserProfile(
            annual_deductible=1500.0,
            deductible_met=1500.0,
        ),
        "claims": [
            make_claim(
                claim_id="CLM-015",
                visit_date=date(2024, 4, 15),
                in_network=True,
                provider_name="Regional Hospital",
                line_items=[
                    schemas.LineItem(
                        service_date=date(2024, 4, 15),
                        provider_name="Regional Hospital",
                        service_description="Outpatient Surgery",
                        billed_amount=3000.0,
                        allowed_amount=1200.0,
                        patient_responsibility=300.0,
                        insurance_paid=900.0,
                        status="partial",
                        reason_code="PR-1",
                    )
                ],
            )
        ],
        "notes": "Deductible fully met; PR-1 charge should trigger accumulator rule.",
    },
    {
        "name": "Deductible not yet met — accumulator rule should not fire",
        "expected_flag": False,
        "expected_types_absent": ["billing_error"],
        "user_profile": schemas.UserProfile(
            annual_deductible=1500.0,
            deductible_met=800.0,
        ),
        "claims": [
            make_claim(
                claim_id="CLM-016",
                visit_date=date(2024, 4, 16),
                in_network=True,
                provider_name="Regional Hospital",
                line_items=[
                    schemas.LineItem(
                        service_date=date(2024, 4, 16),
                        provider_name="Regional Hospital",
                        service_description="Office Visit",
                        billed_amount=300.0,
                        allowed_amount=120.0,
                        patient_responsibility=120.0,
                        insurance_paid=0.0,
                        status="partial",
                        reason_code="PR-1",
                    )
                ],
            )
        ],
        "notes": "Deductible only 800/1500 met — accumulator billing_error rule should NOT fire. PR-1 reason_code_analysis (appeal) may fire, which is correct.",
    },
    # ------------------------------------------------------------------
    # Unbundling rule (CCI edit detection)
    # ------------------------------------------------------------------
    {
        "name": "Unbundling — CPT 93000 and 93005 on same claim",
        "expected_flag": True,
        "claims": [
            make_claim(
                claim_id="CLM-017",
                visit_date=date(2024, 5, 1),
                in_network=True,
                provider_name="Cardiology Group",
                line_items=[
                    make_line_item("Complete ECG", 250.0, cpt_code="93000"),
                    make_line_item("ECG Tracing", 80.0, cpt_code="93005"),
                ],
            )
        ],
        "notes": "93005 is bundled inside 93000 — CCI unbundling rule should fire.",
    },
    {
        "name": "Unbundling — unrelated CPT codes, no CCI pair",
        "expected_flag": False,
        "claims": [
            make_claim(
                claim_id="CLM-018",
                visit_date=date(2024, 5, 2),
                in_network=True,
                provider_name="Family Practice",
                line_items=[
                    make_line_item("Office Visit", 150.0, cpt_code="99213"),
                    make_line_item("Two-View Chest X-Ray", 200.0, cpt_code="71046"),
                ],
            )
        ],
        "notes": "99213 + 71046 are not a CCI pair — unbundling rule must not fire. Clean paid in-network claim.",
    },
    # ------------------------------------------------------------------
    # Coordination of Benefits cross-claim rule
    # ------------------------------------------------------------------
    {
        "name": "COB pattern — CO-22 on two separate claims",
        "expected_flag": True,
        "claims": [
            make_claim(
                claim_id="CLM-019A",
                visit_date=date(2024, 5, 10),
                in_network=True,
                provider_name="Regional Hospital",
                line_items=[
                    make_line_item("Inpatient Surgery", 4000.0, status="denied", reason_code="CO-22"),
                ],
            ),
            make_claim(
                claim_id="CLM-019B",
                visit_date=date(2024, 5, 15),
                in_network=True,
                provider_name="Regional Hospital",
                line_items=[
                    make_line_item("Post-op Follow-up", 350.0, status="denied", reason_code="CO-22"),
                ],
            ),
        ],
        "notes": "CO-22 on 2 claims should trigger coordination_of_benefits cross-claim rule.",
    },
    {
        "name": "COB single claim — cross-claim rule should not fire",
        "expected_flag": False,
        "expected_types_absent": ["coordination_of_benefits"],
        "claims": [
            make_claim(
                claim_id="CLM-020",
                visit_date=date(2024, 5, 20),
                in_network=True,
                provider_name="Specialist Office",
                line_items=[
                    make_line_item("Specialist Visit", 600.0, status="denied", reason_code="CO-22"),
                ],
            )
        ],
        "notes": "Single CO-22 claim — reason_code_analysis fires (correct) but coordination_of_benefits cross-claim rule must NOT fire.",
    },
    # ------------------------------------------------------------------
    # New CARC codes (CO-288, CO-151, CO-170, CO-197, CO-252) — phase 2
    # ------------------------------------------------------------------
    {
        "name": "CARC CO-197 — prior authorization missing",
        "expected_flag": True,
        "claims": [
            make_claim(
                claim_id="CLM-021",
                visit_date=date(2024, 6, 1),
                in_network=True,
                provider_name="Orthopedic Surgery Center",
                line_items=[
                    schemas.LineItem(
                        service_date=date(2024, 6, 1),
                        provider_name="Orthopedic Surgery Center",
                        service_description="Knee Arthroscopy",
                        billed_amount=8500.0,
                        allowed_amount=3200.0,
                        patient_responsibility=1600.0,
                        insurance_paid=0.0,
                        status="denied",
                        reason_code="CO-197",
                    )
                ],
            )
        ],
        "notes": "CO-197 prior auth missing denial — reason_code_analysis should fire with type=appeal.",
    },
    {
        "name": "CARC CO-252 — additional documentation required",
        "expected_flag": True,
        "claims": [
            make_claim(
                claim_id="CLM-022",
                visit_date=date(2024, 6, 5),
                in_network=True,
                provider_name="Diagnostic Imaging",
                line_items=[
                    schemas.LineItem(
                        service_date=date(2024, 6, 5),
                        provider_name="Diagnostic Imaging",
                        service_description="CT Scan Abdomen with Contrast",
                        billed_amount=2200.0,
                        allowed_amount=900.0,
                        patient_responsibility=450.0,
                        insurance_paid=0.0,
                        status="denied",
                        reason_code="CO-252",
                    )
                ],
            )
        ],
        "notes": "CO-252 documentation request — reason_code_analysis should fire with type=billing_error.",
    },
    {
        "name": "CARC CO-151 — frequency of services not supported",
        "expected_flag": True,
        "claims": [
            make_claim(
                claim_id="CLM-023",
                visit_date=date(2024, 6, 10),
                in_network=True,
                provider_name="Memorial Hospital",
                line_items=[
                    schemas.LineItem(
                        service_date=date(2024, 6, 10),
                        provider_name="Memorial Hospital",
                        service_description="Inpatient Observation — Extended Stay",
                        billed_amount=12000.0,
                        allowed_amount=4500.0,
                        patient_responsibility=2250.0,
                        insurance_paid=0.0,
                        status="denied",
                        reason_code="CO-151",
                    )
                ],
            )
        ],
        "notes": "CO-151 frequency-of-services denial — reason_code_analysis should fire with type=appeal.",
    },
    {
        "name": "CARC CO-170 — provider type not covered",
        "expected_flag": True,
        "claims": [
            make_claim(
                claim_id="CLM-024",
                visit_date=date(2024, 6, 15),
                in_network=True,
                provider_name="Behavioral Health Associates",
                line_items=[
                    schemas.LineItem(
                        service_date=date(2024, 6, 15),
                        provider_name="Behavioral Health Associates",
                        service_description="Psychiatric Evaluation",
                        billed_amount=1100.0,
                        allowed_amount=600.0,
                        patient_responsibility=300.0,
                        insurance_paid=0.0,
                        status="denied",
                        reason_code="CO-170",
                    )
                ],
            )
        ],
        "notes": "CO-170 provider type not covered — reason_code_analysis should fire with type=billing_error.",
    },
    {
        "name": "CARC CO-288 — referral absent or not obtained",
        "expected_flag": True,
        "claims": [
            make_claim(
                claim_id="CLM-025",
                visit_date=date(2024, 6, 20),
                in_network=True,
                provider_name="Neurology Specialists",
                line_items=[
                    schemas.LineItem(
                        service_date=date(2024, 6, 20),
                        provider_name="Neurology Specialists",
                        service_description="Neurology Consultation",
                        billed_amount=750.0,
                        allowed_amount=320.0,
                        patient_responsibility=160.0,
                        insurance_paid=0.0,
                        status="denied",
                        reason_code="CO-288",
                    )
                ],
            )
        ],
        "notes": "CO-288 referral absent denial — reason_code_analysis should fire with type=appeal.",
    },
    # ------------------------------------------------------------------
    # CCI pair expansion — new specialties (phase 2)
    # ------------------------------------------------------------------
    {
        "name": "Unbundling — echo with Doppler (93306) billed with color-flow (93325)",
        "expected_flag": True,
        "claims": [
            make_claim(
                claim_id="CLM-026",
                visit_date=date(2024, 7, 1),
                in_network=True,
                provider_name="Cardiology Associates",
                line_items=[
                    make_line_item("Transthoracic Echo with Doppler", 1200.0, cpt_code="93306"),
                    make_line_item("Color-Flow Doppler Echo", 280.0, cpt_code="93325"),
                ],
            )
        ],
        "notes": "93306 bundles 93325 — CCI unbundling rule should fire.",
    },
    {
        "name": "Unbundling — comprehensive metabolic panel (80053) billed with glucose (82947)",
        "expected_flag": True,
        "claims": [
            make_claim(
                claim_id="CLM-027",
                visit_date=date(2024, 7, 10),
                in_network=True,
                provider_name="Quest Diagnostics",
                line_items=[
                    make_line_item("Comprehensive Metabolic Panel", 180.0, cpt_code="80053"),
                    make_line_item("Glucose, Blood", 45.0, cpt_code="82947"),
                ],
            )
        ],
        "notes": "80053 bundles 82947 — CCI unbundling rule should fire.",
    },
    {
        "name": "Unbundling — shoulder arthroscopy with rotator cuff repair (29827) and diagnostic scope (29819)",
        "expected_flag": True,
        "claims": [
            make_claim(
                claim_id="CLM-028",
                visit_date=date(2024, 7, 20),
                in_network=True,
                provider_name="Orthopedic Surgical Center",
                line_items=[
                    make_line_item("Shoulder Arthroscopy with Rotator Cuff Repair", 4500.0, cpt_code="29827"),
                    make_line_item("Diagnostic Shoulder Arthroscopy", 900.0, cpt_code="29819"),
                ],
            )
        ],
        "notes": "29827 bundles 29819 — CCI unbundling rule should fire.",
    },
    # ------------------------------------------------------------------
    # Systemic prior-auth rule
    # ------------------------------------------------------------------
    {
        "name": "Systemic prior-auth — CO-197 on two separate claims",
        "expected_flag": True,
        "claims": [
            make_claim(
                claim_id="CLM-029A",
                visit_date=date(2024, 8, 5),
                in_network=True,
                provider_name="Spine & Orthopedics Group",
                line_items=[
                    make_line_item("Lumbar MRI", 2400.0, status="denied", reason_code="CO-197"),
                ],
            ),
            make_claim(
                claim_id="CLM-029B",
                visit_date=date(2024, 8, 19),
                in_network=True,
                provider_name="Spine & Orthopedics Group",
                line_items=[
                    make_line_item("Physical Therapy Evaluation", 350.0, status="denied", reason_code="CO-197"),
                ],
            ),
        ],
        "notes": "CO-197 on 2 claims from same provider — systemic prior-auth rule should fire with type=appeal.",
    },
    {
        "name": "Systemic prior-auth — single CO-197 claim, cross-claim rule should not fire",
        "expected_flag": False,
        "expected_types_absent": ["appeal"],
        "claims": [
            make_claim(
                claim_id="CLM-030",
                visit_date=date(2024, 8, 25),
                in_network=True,
                provider_name="Outpatient Imaging",
                line_items=[
                    make_line_item("CT Chest with Contrast", 1800.0, status="denied", reason_code="CO-197"),
                ],
            ),
        ],
        "notes": (
            "Single CO-197 claim — reason_code_analysis fires (type=appeal, correct) but the "
            "systemic cross-claim rule must NOT fire a second appeal opportunity. "
            "expected_types_absent is checked: we assert no *additional* appeal from the systemic rule. "
            "Since reason_code_analysis also produces type=appeal, we use a custom check."
        ),
        "systemic_only_check": True,
    },
    # ------------------------------------------------------------------
    # Modifier-based unbundling detection
    # ------------------------------------------------------------------
    {
        "name": "Modifier -25 abuse — E/M with -25 same day as procedure",
        "expected_flag": True,
        "claims": [
            make_claim(
                claim_id="CLM-031",
                visit_date=date(2024, 9, 10),
                in_network=True,
                provider_name="Dermatology Associates",
                line_items=[
                    make_line_item("Office Visit Level 3", 180.0, cpt_code="99213", modifier="-25"),
                    make_line_item("Shave Removal Benign Lesion", 320.0, cpt_code="11300"),
                ],
            )
        ],
        "notes": "E/M 99213 with modifier -25 billed same day as procedure 11300 — modifier abuse rule should fire.",
    },
    {
        "name": "Modifier -25 absent — E/M without -25 same day as procedure, rule must not fire",
        "expected_flag": False,
        "expected_types_absent": ["billing_error"],
        "claims": [
            make_claim(
                claim_id="CLM-032",
                visit_date=date(2024, 9, 12),
                in_network=True,
                provider_name="Dermatology Associates",
                line_items=[
                    make_line_item("Office Visit Level 3", 180.0, cpt_code="99213"),
                    make_line_item("Shave Removal Benign Lesion", 320.0, cpt_code="11300"),
                ],
            )
        ],
        "notes": "E/M without modifier -25 + procedure — modifier abuse rule must NOT fire.",
    },
    {
        "name": "CCI bypass with modifier -59 — modifier abuse fires, CCI rule skips",
        "expected_flag": True,
        "claims": [
            make_claim(
                claim_id="CLM-033",
                visit_date=date(2024, 9, 18),
                in_network=True,
                provider_name="Cardiology Center",
                line_items=[
                    make_line_item("Echocardiography Complete (93306)", 1800.0, cpt_code="93306"),
                    make_line_item("Doppler Color-Flow Mapping (93325)", 420.0, cpt_code="93325", modifier="-59"),
                ],
            )
        ],
        "notes": (
            "CCI pair 93306/93325 present AND component 93325 has modifier -59. "
            "CCI rule should skip; modifier abuse rule should fire with lower confidence."
        ),
    },
    {
        "name": "CCI pair no modifier — CCI unbundling fires, modifier abuse must not add duplicate",
        "expected_flag": True,
        "claims": [
            make_claim(
                claim_id="CLM-034",
                visit_date=date(2024, 9, 20),
                in_network=True,
                provider_name="Cardiology Center",
                line_items=[
                    make_line_item("Echocardiography Complete (93306)", 1800.0, cpt_code="93306"),
                    make_line_item("Doppler Color-Flow Mapping (93325)", 420.0, cpt_code="93325"),
                ],
            )
        ],
        "notes": (
            "CCI pair 93306/93325 with NO modifier — CCI unbundling rule fires. "
            "Modifier abuse rule must NOT also fire (no modifier present)."
        ),
    },
    # -----------------------------------------------------------------------
    # CLM-035 / CLM-036: out-of-network false-positive regression cases
    # Mirrors the real-world bug: EOB says "Status: Network" (in-network claim)
    # but PDF fine print contains "out of network" in disclaimers.  The rule
    # must NOT fire when network_confidence is "medium" (text-only detection).
    # -----------------------------------------------------------------------
    {
        "name": "OON false-positive: in-network claim, medium-confidence text detection — must not flag",
        "expected_flag": False,
        "expected_types_absent": ["out_of_network"],
        "claims": [
            make_claim(
                claim_id="CLM-035",
                visit_date=date(2026, 1, 29),
                in_network=True,
                provider_name="T Bullard Anesthesia",
                network_status="out_of_network",
                network_confidence="medium",   # text-based detection — not reliable enough
                line_items=[
                    make_line_item("Anesthesia (00840)", 822.0),
                ],
            )
        ],
        "notes": (
            "Simulates BCBS EOB: claim is in-network (Status: Network) but PDF text "
            "contains 'out of network' in fine print. Parser emits network_status="
            "out_of_network with confidence=medium. Rule must NOT fire."
        ),
    },
    {
        "name": "OON true positive: explicit out-of-network, high confidence — should flag",
        "expected_flag": True,
        "claims": [
            make_claim(
                claim_id="CLM-036",
                visit_date=date(2026, 1, 29),
                in_network=False,
                provider_name="Out-of-Network Specialist",
                network_status="out_of_network",
                network_confidence="high",     # structured/explicit field — reliable
                line_items=[
                    make_line_item("Office Visit (99213)", 500.0),
                ],
            )
        ],
        "notes": (
            "Explicit out-of-network from structured field with high confidence. "
            "Rule should fire and flag balance billing opportunity."
        ),
    },
    # ── CLM-037: TN — denied item tagged plan_exclusion must NOT trigger appeal ────
    {
        "name": "CLM-037: TN — hard plan exclusion should not generate appeal",
        "expected_flag": False,
        "expected_types_absent": ["appeal"],
        "claims": [
            make_claim(
                claim_id="CLM-037",
                visit_date=date(2025, 11, 11),
                in_network=None,
                network_status="out_of_network",
                network_confidence="high",
                line_items=[
                    schemas.LineItem(
                        service_date=date(2025, 11, 11),
                        provider_name="M TEMPLE",
                        service_description="Hearing Aid",
                        billed_amount=328.0,
                        allowed_amount=53.20,
                        patient_responsibility=297.0,
                        insurance_paid=0.0,
                        status="denied",
                        reason_code="4W",
                        # Plan explicitly does not cover hearing aids — hard exclusion.
                        # Appeal rule must be suppressed.
                        notes="plan_exclusion",
                    )
                ],
            )
        ],
        "notes": (
            "Hearing aid claim denied with plan_exclusion note (4W code = plan does not cover). "
            "No appeal opportunity should be generated — hard contract exclusion."
        ),
    },
    # ── CLM-038: TN — patient owes $0 on denied item, no financial recovery possible ─
    {
        "name": "CLM-038: TN — denied item with $0 patient responsibility must NOT trigger appeal",
        "expected_flag": False,
        "expected_types_absent": ["appeal"],
        "claims": [
            make_claim(
                claim_id="CLM-038",
                visit_date=date(2025, 11, 11),
                in_network=True,
                line_items=[
                    schemas.LineItem(
                        service_date=date(2025, 11, 11),
                        provider_name="Test Provider",
                        service_description="Duplicate unit denied (HH)",
                        billed_amount=150.0,
                        allowed_amount=0.0,
                        patient_responsibility=0.0,
                        insurance_paid=0.0,
                        status="denied",
                        reason_code="HH",
                        notes=None,
                    )
                ],
            )
        ],
        "notes": (
            "Denied item where patient owes $0 (insurance absorbed / above-daily-limit). "
            "No financial recovery possible — appeal suggestion must not fire."
        ),
    },
    # ── CLM-039: TP — OON lab/referred services, patient had no provider choice ───
    {
        "name": "CLM-039: TP — OON laboratory services should trigger referred-ancillary rule",
        "expected_flag": True,
        "claims": [
            make_claim(
                claim_id="CLM-039",
                visit_date=date(2025, 11, 20),
                in_network=False,
                network_status="out_of_network",
                network_confidence="high",
                provider_name="WAKEMED RALEIGH",
                line_items=[
                    schemas.LineItem(
                        service_date=date(2025, 11, 20),
                        provider_name="WAKEMED RALEIGH",
                        service_description="Laboratory Services",
                        billed_amount=403.0,
                        allowed_amount=183.54,
                        patient_responsibility=403.0,
                        insurance_paid=0.0,
                        status="paid",
                        reason_code="V6",
                        notes=None,
                    )
                ],
            )
        ],
        "notes": (
            "OON lab services at WakeMed — patient went to previously in-network urgent care, "
            "contract was terminated. Referred ancillary rule must fire with in-network exception guidance."
        ),
    },
    # ── CLM-040: TN — OON specialist visit (self-selected) should NOT fire ancillary rule ─
    {
        "name": "CLM-040: TN — OON self-selected specialist must NOT trigger referred-ancillary rule",
        "expected_flag": False,
        "expected_types_absent": ["out_of_network"],
        "claims": [
            make_claim(
                claim_id="CLM-040",
                visit_date=date(2025, 11, 20),
                in_network=False,
                network_status="out_of_network",
                # Medium confidence — text-body match only, no structured status field.
                # Rule should not fire (guard requires high confidence for generic OON rule).
                network_confidence="medium",
                provider_name="Private Specialist MD",
                line_items=[
                    make_line_item(
                        "Office Consultation — self-referred specialist",
                        350.0,
                        status="paid",
                    )
                ],
            )
        ],
        "notes": (
            "OON specialist self-selected by patient with only medium-confidence network detection. "
            "No referred/ancillary keywords — neither OON rule nor ancillary rule should fire."
        ),
    },
]


def classify_case(expected_flag: bool, opportunities_found: bool) -> str:
    if expected_flag and opportunities_found:
        return "TP"
    if not expected_flag and not opportunities_found:
        return "TN"
    if not expected_flag and opportunities_found:
        return "FP"
    return "FN"


def compute_metrics(tp: int, fp: int, fn: int, tn: int) -> Dict[str, float]:
    total = tp + fp + fn + tn
    accuracy = (tp + tn) / total if total else 0.0
    precision = tp / (tp + fp) if (tp + fp) else 0.0
    recall = tp / (tp + fn) if (tp + fn) else 0.0
    f1 = (2 * precision * recall / (precision + recall)) if (precision + recall) else 0.0
    return {
        "accuracy": accuracy,
        "precision": precision,
        "recall": recall,
        "f1": f1,
    }


def run_validation() -> Dict[str, Any]:
    print("=" * 80)
    print("CONFIDENCE VALIDATION HARNESS")
    print("=" * 80)

    tp = fp = fn = tn = 0

    for index, case in enumerate(TEST_CASES, start=1):
        user_profile = case.get("user_profile", None)
        opportunities = _identify_savings_opportunities(case["claims"], user_profile)

        # Some cases want to assert a specific type is absent (e.g. NSA on non-emergency OON).
        # expected_flag=False + expected_types_absent=[...] means: those types should NOT fire.
        # fired=True means one of the absent types incorrectly appeared → FP.
        #
        # systemic_only_check=True: single CO-197 claim produces exactly 1 appeal opp (from
        # reason_code_analysis). The systemic cross-claim rule must NOT add a second one.
        # fired=True (FP) if 2+ appeal opportunities exist; fired=False (TN) if exactly 1.
        if case.get("systemic_only_check"):
            appeal_opps = [opp for opp in opportunities if opp.type == "appeal"]
            fired = len(appeal_opps) > 1  # >1 means systemic rule incorrectly fired
        elif "expected_types_absent" in case:
            absent_types = set(case["expected_types_absent"])
            fired = any(opp.type in absent_types for opp in opportunities)
        else:
            fired = len(opportunities) > 0
        label = classify_case(case["expected_flag"], fired)

        if label == "TP":
            tp += 1
        elif label == "FP":
            fp += 1
        elif label == "FN":
            fn += 1
        else:
            tn += 1

        print(f"\n[{index}] {case['name']}")
        print(f"Expected flag: {case['expected_flag']} | Actual flag: {fired} | Class: {label}")
        print(f"Notes: {case['notes']}")

        if opportunities:
            print("Opportunities:")
            for opp in opportunities:
                print(
                    f"  - {opp.type} | claim={opp.claim_id} | "
                    f"confidence={opp.confidence_score:.2f} ({opp.confidence_level})"
                )

    metrics = compute_metrics(tp, fp, fn, tn)

    print("\n" + "=" * 80)
    print("SUMMARY")
    print("=" * 80)
    print(f"TP: {tp} | FP: {fp} | FN: {fn} | TN: {tn}")
    print(f"Accuracy : {metrics['accuracy']:.2%}")
    print(f"Precision: {metrics['precision']:.2%}")
    print(f"Recall   : {metrics['recall']:.2%}")
    print(f"F1 Score : {metrics['f1']:.2%}")

    print("\nThreshold guidance:")
    print("- Target precision >= 85% (avoid false alarms)")
    print("- Target recall    >= 80% (catch most real issues)")

    return {
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "tn": tn,
        "metrics": metrics,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Run confidence validation harness with optional gate thresholds.")
    parser.add_argument("--min-precision", type=float, default=0.85, help="Minimum precision as decimal, e.g. 0.85")
    parser.add_argument("--min-recall", type=float, default=0.80, help="Minimum recall as decimal, e.g. 0.80")
    parser.add_argument("--max-false-positives", type=int, default=0, help="Maximum allowed false positives")
    args = parser.parse_args()

    results = run_validation()
    metrics = results["metrics"]
    fp = int(results["fp"])

    failures = []
    if metrics["precision"] < args.min_precision:
        failures.append(
            f"precision {metrics['precision']:.2%} is below minimum {args.min_precision:.2%}"
        )
    if metrics["recall"] < args.min_recall:
        failures.append(
            f"recall {metrics['recall']:.2%} is below minimum {args.min_recall:.2%}"
        )
    if fp > args.max_false_positives:
        failures.append(
            f"false positives {fp} exceed max allowed {args.max_false_positives}"
        )

    if failures:
        print("\nGate decision: FAIL")
        for failure in failures:
            print(f"- {failure}")
        return 2

    print("\nGate decision: PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
