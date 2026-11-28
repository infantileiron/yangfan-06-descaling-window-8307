from fastapi import APIRouter, Depends

from src.business.profile import PROFILE
from src.controllers import workspace
from src.routes.dependencies import analyst, current_account, reviewer
from src.schemas.requests import (
    Import,
    ObservationBatch,
    ReopeningRequest,
    ReviewRequest,
    RunRequest,
)
from src.services import audit, datasets, exports, reopening, reviews, runs

router = APIRouter(dependencies=[Depends(current_account)])


@router.get("/profile")
def profile():
    return PROFILE


@router.get("/datasets")
def list_datasets():
    return datasets.list_datasets()


@router.post("/datasets")
def import_dataset(body: Import, account=Depends(analyst)):
    return datasets.ingest(body.name, body.csv, account.email)


router.add_api_route("/datasets/{dataset_id}", workspace.dataset_details, methods=["GET"])
router.add_api_route("/datasets/{dataset_id}/csv", workspace.dataset_csv, methods=["GET"])


@router.get("/runs")
def list_runs():
    return runs.list_runs()


@router.post("/runs", status_code=202)
def queue_run(body: RunRequest, account=Depends(analyst)):
    return runs.submit(body, account.email)


router.add_api_route("/runs/{run_id}", workspace.run_details, methods=["GET"])
router.add_api_route("/runs/{run_id}/csv", exports.download, methods=["GET"])
router.add_api_route("/runs/{run_id}/handoff.csv", exports.signed_download, methods=["GET"])


@router.post("/runs/{run_id}/review", status_code=201)
def review_run(run_id: str, body: ReviewRequest, account=Depends(reviewer)):
    return reviews.sign(run_id, body, account.email)


router.add_api_route("/reviews", reviews.list_reviews, methods=["GET"])
router.add_api_route("/audit", audit.recent, methods=["GET"])


@router.get("/reopening/observations")
def list_observations():
    return reopening.list_observations()


@router.post("/reopening/observations", status_code=201)
def ingest_observations(body: ObservationBatch, account=Depends(analyst)):
    count = reopening.ingest_observations([item.model_dump() for item in body.items], account.email)
    return {"ingested": count}


@router.post("/reopening/seed", status_code=201)
def seed_observations(account=Depends(analyst)):
    return {"ingested": reopening.seed_demo(account.email)}


@router.get("/reopening/reports")
def list_reopening_reports():
    return reopening.list_reports()


@router.post("/reopening/reports", status_code=201)
def create_reopening_report(body: ReopeningRequest, account=Depends(current_account)):
    handoff_at = reopening.parse_handoff(body.handoff_at)
    return reopening.handoff_report(handoff_at, account.email, body.point_ids)
