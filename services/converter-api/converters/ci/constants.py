"""Names, limits and lookup tables of the CI converter."""

from __future__ import annotations

import re

GITHUB = "github"
GITLAB = "gitlab"
CIRCLECI = "circleci"
JENKINS = "jenkins"
AZURE = "azure"
SYSTEMS = (GITHUB, GITLAB, CIRCLECI, JENKINS, AZURE)

LABELS = {
    GITHUB: "GitHub Actions",
    GITLAB: "GitLab CI",
    CIRCLECI: "CircleCI",
    JENKINS: "Jenkins",
    AZURE: "Azure Pipelines",
}

FILE_NAMES = {
    GITHUB: ".github/workflows/ci.yml",
    GITLAB: ".gitlab-ci.yml",
    CIRCLECI: ".circleci/config.yml",
    JENKINS: "Jenkinsfile",
    AZURE: "azure-pipelines.yml",
}

# The same limit as the compose converter: a large real pipeline is a few hundred lines.
MAX_CONFIG_CHARS = 100_000
# Jenkinsfiles nest a few levels deep; this stops a crafted input from recursing for long.
MAX_GROOVY_DEPTH = 40

# Neutral references inside model strings. Parsers turn each system's syntax for a variable,
# a secret, a matrix value or a built-in value into one of these; renderers write it back in
# the syntax of the target. The brackets do not occur in real pipeline files.
REF_OPEN = "\u27e6"
REF_CLOSE = "\u27e7"
TOKEN = re.compile("\u27e6(var|secret|matrix|builtin):([^\u27e7]+)\u27e7")
VAR = "var"
CREDENTIAL = "secret"
MATRIX = "matrix"
BUILTIN = "builtin"

# Step kinds of the model.
RUN = "run"
CHECKOUT = "checkout"
SETUP = "setup"
CACHE = "cache"
UPLOAD = "upload"
DOWNLOAD = "download"

# Step conditions of the model: run after a failure, or whatever happened before.
ALWAYS = "always"
FAILURE = "failure"

# Runner operating systems of the model.
LINUX = "linux"
WINDOWS = "windows"
MACOS = "macos"

# Built-in values each system offers, by neutral name: (expression for fields, environment
# variable for shell commands).
BUILTINS: dict[str, dict[str, tuple[str, str]]] = {
    GITHUB: {
        "sha": ("${{ github.sha }}", "GITHUB_SHA"),
        "branch": ("${{ github.ref_name }}", "GITHUB_REF_NAME"),
        "run_number": ("${{ github.run_number }}", "GITHUB_RUN_NUMBER"),
        "workspace": ("${{ github.workspace }}", "GITHUB_WORKSPACE"),
    },
    GITLAB: {
        "sha": ("$CI_COMMIT_SHA", "CI_COMMIT_SHA"),
        "branch": ("$CI_COMMIT_REF_NAME", "CI_COMMIT_REF_NAME"),
        "run_number": ("$CI_PIPELINE_IID", "CI_PIPELINE_IID"),
        "workspace": ("$CI_PROJECT_DIR", "CI_PROJECT_DIR"),
    },
    CIRCLECI: {
        "sha": ("$CIRCLE_SHA1", "CIRCLE_SHA1"),
        "branch": ("$CIRCLE_BRANCH", "CIRCLE_BRANCH"),
        "run_number": ("$CIRCLE_BUILD_NUM", "CIRCLE_BUILD_NUM"),
        "workspace": ("$CIRCLE_WORKING_DIRECTORY", "CIRCLE_WORKING_DIRECTORY"),
    },
    JENKINS: {
        "sha": ("${env.GIT_COMMIT}", "GIT_COMMIT"),
        "branch": ("${env.BRANCH_NAME}", "BRANCH_NAME"),
        "run_number": ("${env.BUILD_NUMBER}", "BUILD_NUMBER"),
        "workspace": ("${env.WORKSPACE}", "WORKSPACE"),
    },
    AZURE: {
        "sha": ("$(Build.SourceVersion)", "BUILD_SOURCEVERSION"),
        "branch": ("$(Build.SourceBranchName)", "BUILD_SOURCEBRANCHNAME"),
        "run_number": ("$(Build.BuildId)", "BUILD_BUILDID"),
        "workspace": ("$(Build.SourcesDirectory)", "BUILD_SOURCESDIRECTORY"),
    },
}
# Azure macro names of the built-in values, as written in $(...).
AZURE_MACROS = {
    "Build.SourceVersion": "sha",
    "Build.SourceBranchName": "branch",
    "Build.BuildId": "run_number",
    "Build.SourcesDirectory": "workspace",
}
# GitHub contexts of the built-in values, as written in ${{ ... }}.
GITHUB_CONTEXTS = {
    "github.sha": "sha",
    "github.ref_name": "branch",
    "github.run_number": "run_number",
    "github.workspace": "workspace",
}

# Language setup steps: tool -> GitHub action, its version input, Azure task, its version
# input and the official Docker image that holds the tool.
SETUP_TOOLS = {
    "node": ("actions/setup-node", "node-version", "NodeTool@0", "versionSpec", "node"),
    "python": (
        "actions/setup-python",
        "python-version",
        "UsePythonVersion@0",
        "versionSpec",
        "python",
    ),
    "go": ("actions/setup-go", "go-version", "GoTool@0", "version", "golang"),
}
GITHUB_ACTION_VERSIONS = {
    "actions/checkout": "v4",
    "actions/setup-node": "v4",
    "actions/setup-python": "v5",
    "actions/setup-go": "v5",
    "actions/cache": "v4",
    "actions/upload-artifact": "v4",
    "actions/download-artifact": "v4",
}
GITHUB_CHECKOUT = "actions/checkout"
GITHUB_CACHE = "actions/cache"
GITHUB_UPLOAD = "actions/upload-artifact"
GITHUB_DOWNLOAD = "actions/download-artifact"

AZURE_CACHE = "Cache@2"
AZURE_PUBLISH = "PublishPipelineArtifact@1"
AZURE_DOWNLOAD = "DownloadPipelineArtifact@2"
AZURE_SCRIPT_TASKS = {"CmdLine@2": "", "Bash@3": "bash", "PowerShell@2": "powershell"}

# Runner images of each system, by operating system.
GITHUB_RUNNERS = {LINUX: "ubuntu-latest", WINDOWS: "windows-latest", MACOS: "macos-latest"}
AZURE_IMAGES = {LINUX: "ubuntu-latest", WINDOWS: "windows-latest", MACOS: "macOS-latest"}
GITLAB_RUNNER_TAGS = {WINDOWS: "saas-windows-medium-amd64", MACOS: "saas-macos-medium-m1"}
CIRCLECI_MACHINE = "ubuntu-2404:current"
CIRCLECI_VERSION = "2.1"

# Shells each system names in a step, mapped to the model.
SHELLS = ("bash", "sh", "pwsh", "powershell", "cmd", "python")
JENKINS_SHELL_STEPS = {"sh": "", "bat": "cmd", "powershell": "powershell", "pwsh": "pwsh"}

# GitLab top-level keys that are not jobs.
GITLAB_KEYWORDS = frozenset(
    {
        "after_script",
        "before_script",
        "cache",
        "default",
        "image",
        "include",
        "pages",
        "services",
        "stages",
        "types",
        "variables",
        "workflow",
        "spec",
    }
)
GITLAB_DEFAULT_STAGES = ("build", "test", "deploy")
GITLAB_TIMEOUT_PART = re.compile(
    r"(\d+)\s*(d|days?|h|hr|hrs|hours?|m|min|mins|minutes?|s|sec|seconds?)\b"
)

# Jenkins blocks whose body is Groovy code, kept as text instead of being parsed.
GROOVY_RAW_BLOCKS = frozenset({"script", "expression"})

GLOB_TO_REGEX = re.compile(r"[.^$+?(){}\[\]|\\]")
JOB_ID_INVALID = re.compile(r"[^a-z0-9_-]+")
VARIABLE_NAME_INVALID = re.compile(r"[^A-Za-z0-9_]")
VARIABLE_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

# Targets that run always and failure steps after the other steps of a job (GitLab CI in
# after_script, Jenkins in post), whatever their place in the source.
MOVES_FINAL_STEPS = (GITLAB, JENKINS)
# How a note names when a step runs.
WHEN_TEXT = {ALWAYS: "always", FAILURE: "on failure"}
