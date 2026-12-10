from contextlib import redirect_stdout
from os import devnull

from firebase_admin import initialize_app
from firebase_functions import https_fn
from pydantic import ValidationError

from allocations import compute_allocations
from models import Tournament

initialize_app()


@https_fn.on_call(region="europe-west1", timeout_sec=540, concurrency=1)
def allocate_tournament(req: https_fn.CallableRequest) -> dict:
    if req.auth is None:
        raise https_fn.HttpsError(https_fn.FunctionsErrorCode.UNAUTHENTICATED,
                                  "Une connexion Firebase est nécessaire.")
    try:
        tournament = Tournament.model_validate(req.data)
    except ValidationError as exc:
        issues = [{"path": list(e["loc"]), "message": e["msg"]}
                  for e in exc.errors(include_url=False, include_input=False)]
        raise https_fn.HttpsError(https_fn.FunctionsErrorCode.INVALID_ARGUMENT,
                                  "Le tournoi ne respecte pas le contrat JSON.", issues) from exc
    # The CLI prints individual appointments. Keep them out of Cloud Logging.
    # This function runs one request at a time per instance.
    with open(devnull, "w", encoding="utf-8") as quiet, redirect_stdout(quiet):
        return compute_allocations(tournament)
