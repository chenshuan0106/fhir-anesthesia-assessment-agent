"""命令列工具：python -m anesthesia_agent.cli <patient_id> [options]"""
from __future__ import annotations

import argparse
import asyncio
import json
from datetime import date

from .agent import AnesthesiaAssessmentAgent
from .config import Settings
from .models import AssessmentRequest, Questionnaire, SurgeryInfo


def main() -> None:
    p = argparse.ArgumentParser(description="FHIR 麻醉前評估")
    p.add_argument("patient_id")
    p.add_argument("--procedure")
    p.add_argument("--date", type=date.fromisoformat, help="手術日期 YYYY-MM-DD")
    p.add_argument("--high-risk-surgery", action=argparse.BooleanOptionalAction, help="未指定視為未知")
    p.add_argument("--emergency", action="store_true")
    p.add_argument("--anesthesia", default="unknown", choices=["general", "regional", "neuraxial", "sedation", "unknown"])
    p.add_argument("--opioids", action="store_true", help="術後預期使用鴉片類藥物")
    p.add_argument("--mallampati", type=int, choices=[1, 2, 3, 4])
    p.add_argument("--narrative", action="store_true", help="呼叫 Dify 產生敘述")
    p.add_argument("--write-back", action="store_true", help="以 preliminary 狀態寫回 FHIR")
    p.add_argument("--json", action="store_true", help="輸出完整 JSON")
    args = p.parse_args()

    req = AssessmentRequest(
        patient_id=args.patient_id,
        surgery=SurgeryInfo(
            procedure=args.procedure,
            scheduled_date=args.date,
            high_risk_surgery=args.high_risk_surgery,
            emergency=args.emergency,
            anesthesia_type=args.anesthesia,
            postoperative_opioids=True if args.opioids else None,
        ),
        questionnaire=Questionnaire(mallampati=args.mallampati),
        include_narrative=args.narrative,
        write_back=args.write_back,
    )
    result = asyncio.run(AnesthesiaAssessmentAgent(Settings.from_env()).run(req))
    if args.json:
        print(json.dumps(result.model_dump(mode="json"), ensure_ascii=False, indent=2))
        return
    print(result.summary)
    if n := result.narrative:
        if n.text:
            print(f"\n【{n.label}｜模型：{n.model}（{n.deployment}）】\n{n.text}")
        else:
            print(f"\n生成式 AI 敘述未提供（{n.status}）：{'；'.join(n.reasons)}")
    if result.write_back:
        print(f"\n寫回 FHIR：{'成功 ' + ', '.join(result.write_back.created) if result.write_back.success else '失敗 ' + (result.write_back.error or '')}")
    print(f"\n{result.disclaimer}")


if __name__ == "__main__":
    main()
