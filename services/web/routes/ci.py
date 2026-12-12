"""The CI converter page."""

from __future__ import annotations

from fastapi import APIRouter, Form, Request, UploadFile
from fastapi.responses import HTMLResponse

from conversions import converter_service
from examples import CI_EXAMPLES
from models import CiForm
from rendering import page, tool_page
from settings import CI_DEFAULT_TARGETS, CI_PAGE, CI_RESULT

router = APIRouter()


@router.get("/ci-converter", response_class=HTMLResponse)
def ci_form(request: Request, example: str | None = None) -> HTMLResponse:
    """The empty form, or the form filled with the example of one CI system. An unknown
    example name gets the GitHub Actions example."""
    if not example:
        return page(request, CI_PAGE, CiForm("").context())
    source = example if example in CI_EXAMPLES else "github"
    form = CiForm(CI_EXAMPLES[source], source, CI_DEFAULT_TARGETS[source])
    return page(request, CI_PAGE, form.context())


@router.post("/ci-converter", response_class=HTMLResponse)
async def ci_convert(
    request: Request,
    config: str = Form(""),
    config_file: UploadFile | None = None,
    source: str = Form("github"),
    target: str = Form("gitlab"),
) -> HTMLResponse:
    """Convert the posted pipeline config and show the result."""
    form = CiForm(config, source, target)
    outcome = await converter_service(request).ci(form, config_file)
    return tool_page(request, CI_PAGE, CI_RESULT, outcome)
