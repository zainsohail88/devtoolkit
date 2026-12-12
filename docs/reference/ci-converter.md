# CI converter

This page shows how a pipeline converts between GitHub Actions, GitLab CI, CircleCI, Jenkins and Azure Pipelines. The [API reference](api.md#ci-converter) describes the endpoint.

Each system has a parser into one shared model and a renderer out of it, so every direction works the same way. Anything that does not map exactly is listed in `notes` and never guessed. The output is a single file for the target.

## Inputs and outputs

| System | Name in the API | Input | Output file |
|--------|-----------------|-------|-------------|
| GitHub Actions | `github` | One workflow | `.github/workflows/ci.yml` |
| GitLab CI | `gitlab` | `.gitlab-ci.yml` | `.gitlab-ci.yml` |
| CircleCI | `circleci` | `.circleci/config.yml`, version 2 or 2.1 | `.circleci/config.yml` |
| Jenkins | `jenkins` | A declarative `Jenkinsfile` | `Jenkinsfile` |
| Azure Pipelines | `azure` | `azure-pipelines.yml` with `stages`, `jobs` or `steps` | `azure-pipelines.yml` |

A source that equals the target returns a 400 with the error "The source and target are both GitHub Actions. Pick another target." There is nothing to convert.

YAML inputs go through the same size, depth and alias limits as the other converters. Scalars stay strings, so `on:` stays a key and `3.10` stays a version.

The Jenkins parser reads the declarative subset: `pipeline`, `agent`, `environment`, `options`, `triggers`, `stages`, `stage`, `steps`, `parallel`, nested `stages`, `matrix`, `when` and `post`. A file that does not start with `pipeline {` is a scripted pipeline and returns a 400. `script { }` and `expression { }` blocks are kept out of the result and listed in the notes.

## Jobs and their order

| Model | GitHub Actions | GitLab CI | CircleCI | Jenkins | Azure Pipelines |
|-------|----------------|-----------|----------|---------|-----------------|
| Job | `jobs.<id>` | A top-level job | `jobs.<id>` plus a workflow entry | A `stage` with `steps` | `jobs[].job` |
| Display name | `name` | The job key | (none) | The stage name | `displayName` |
| Dependencies | `needs` | `needs`; without it, every job of the stage before | `requires` | Stage order; `parallel` for jobs that can run together | `dependsOn` |
| Stages | (none) | `stages` | (none) | (none) | `stages`, which wait for the stage before unless `dependsOn` says otherwise |
| Timeout | `timeout-minutes` | `timeout` | Note | `options { timeout(...) }` | `timeoutInMinutes` |
| May fail | `continue-on-error` | `allow_failure` | Note | `catchError(buildResult: 'SUCCESS')` | `continueOnError` |

Job ids become lowercase names that every system accepts (`Build App` becomes `build-app`). Azure ids use underscores. A GitLab job without `needs` waits for every job of the stage before it. The converter writes that out as dependencies.

Targets with stages get one stage per level of the dependency graph, named after the job when the level has one job. A GitLab or Azure source keeps its own stage names. Jenkins runs the jobs of one level in a `parallel` block. A matrix stage cannot sit in a `parallel` block, so such a level runs one stage after another and the notes say so.

## Where jobs run

| Model | GitHub Actions | GitLab CI | CircleCI | Jenkins | Azure Pipelines |
|-------|----------------|-----------|----------|---------|-----------------|
| Linux | `runs-on: ubuntu-latest` | Runner default | `machine: {image: ubuntu-2404:current}` | `agent any` | `vmImage: ubuntu-latest` |
| Windows | `windows-latest` | Tag `saas-windows-medium-amd64` | Linux with a note | `agent { label 'windows' }` | `windows-latest` |
| macOS | `macos-latest` | Tag `saas-macos-medium-m1` | `macos: {xcode: 16.0.0}` with a note | `agent { label 'macos' }` | `macOS-latest` |
| Self-hosted label | `runs-on: [self-hosted, <labels>]` | `tags` | `machine: true` with `resource_class` | `agent { label '<label>' }` | `pool: {name: <pool>}` |
| Container image | `container` | `image` | The first `docker` image | `agent { docker { image '...' } }` | `container` |
| Services | `services` | `services` with `alias` | Extra `docker` images, on localhost | Note | `resources.containers` and job `services` |

Each label and runner tag the converter writes gets a note, since it depends on your runners. CircleCI runs extra containers on localhost, not under their service names. The notes say so in both directions.

## Steps

| Model | GitHub Actions | GitLab CI | CircleCI | Jenkins | Azure Pipelines |
|-------|----------------|-----------|----------|---------|-----------------|
| Shell command | `run` | A `script` entry | `run` | `sh`, `bat`, `pwsh` or `powershell` | `script`, `bash`, `pwsh` or `powershell` |
| Step name | `name` | (none) | `run.name` | `label` | `displayName` |
| Step env | `env` | Job `variables` | `run.environment` | `withEnv([...])` | `env` |
| Working directory | `working-directory` | `cd` before and after | `working_directory` | `dir('...')` | `workingDirectory` |
| Checkout | `actions/checkout` | Implicit; `GIT_STRATEGY: none` when absent | `checkout` | Implicit; `skipDefaultCheckout()` when absent | Implicit; `checkout: none` when absent |
| Language setup | `actions/setup-node`, `setup-python`, `setup-go` | The official image (`node:20`) | The official image | The official image as a docker agent | `NodeTool@0`, `UsePythonVersion@0`, `GoTool@0` |
| Cache | `actions/cache` | `cache` with `key.files` | `restore_cache` and `save_cache` | Note | `Cache@2` |
| Upload artifact | `actions/upload-artifact` | `artifacts` | `store_artifacts` | `archiveArtifacts` | `PublishPipelineArtifact@1` or `publish` |
| Download artifact | `actions/download-artifact` | Implicit for the jobs it needs | Note | Note | `DownloadPipelineArtifact@2` or `download: current` |
| Run always | `if: always()` | `after_script` | `when: always` | `post { always { } }` | `condition: always()` |
| Run on failure | `if: failure()` | `after_script` that checks `CI_JOB_STATUS` | `when: on_fail` | `post { failure { } }` | `condition: failed()` |

GitLab CI and Jenkins run always and failure steps after the other steps of the job. When such a step comes before other steps in the source, a note says so. A Jenkins stage gets one `post` section that holds both blocks. Azure `succeededOrFailed()` becomes always, with a note that the step then also runs after a cancel. A GitLab job with `when: on_failure` converts without that condition and gets a note.

A setup step turns into the official image of the tool only when the job has no image. Otherwise it is left out with a note. A `20.x` version becomes the image tag `20`.

Cache keys keep their prefix and the files they hash. GitLab hashes at most two files. Azure caches one path per task and publishes one path per artifact task, so the rest are noted.

Azure runs a multi-line script to the end even when a line fails. The converted script starts with `set -e`, so it stops at the first failure as in the other systems.

## Variables, secrets and built-in values

| Model | GitHub Actions | GitLab CI | CircleCI | Jenkins | Azure Pipelines |
|-------|----------------|-----------|----------|---------|-----------------|
| Pipeline variables | `env` | `variables` | Each job `environment` | `environment { }` | `variables` |
| Variable reference | `${{ env.X }}` or `${{ vars.X }}` | `$X` | `$X` | `${env.X}` | `$(X)` |
| Secret reference | `${{ secrets.X }}` | `$X` | `$X` | `X = credentials('X')` | `$(X)` |
| Matrix value | `${{ matrix.x }}` | `$x` | `<< parameters.x >>` | `${x}` | `$(x)` |
| Commit SHA | `github.sha` | `CI_COMMIT_SHA` | `CIRCLE_SHA1` | `GIT_COMMIT` | `Build.SourceVersion` |
| Branch name | `github.ref_name` | `CI_COMMIT_REF_NAME` | `CIRCLE_BRANCH` | `BRANCH_NAME` | `Build.SourceBranchName` |
| Run number | `github.run_number` | `CI_PIPELINE_IID` | `CIRCLE_BUILD_NUM` | `BUILD_NUMBER` | `Build.BuildId` |
| Workspace | `github.workspace` | `CI_PROJECT_DIR` | `CIRCLE_WORKING_DIRECTORY` | `WORKSPACE` | `Build.SourcesDirectory` |

On GitHub Actions a variable the config reads but does not set becomes a repository variable, `${{ vars.X }}`, and a note lists those variables.

Windows shells read references in their own form. On a Windows runner GitLab CI scripts use `$env:X`. Jenkins `pwsh` and `powershell` steps use `$env:X` and `bat` steps use `%X%`. A Jenkins step without a shell on a Windows agent becomes `pwsh`, as GitHub Actions runs it, with a note.

The notes list every secret the target needs, with where to add it. CircleCI does not expand references in environment values, so such a value is left out with a note. Variable names with characters a shell does not allow (`node-version`) become `node_version`. Other expressions stay as written and get a note.

## Matrices

| GitHub Actions | GitLab CI | CircleCI | Jenkins | Azure Pipelines |
|----------------|-----------|----------|---------|-----------------|
| `strategy.matrix` axes or `include` alone | `parallel.matrix` | Workflow `matrix.parameters`, `exclude` | `matrix { axes { } excludes { } }` | `strategy.matrix`, one entry per combination |

The stage inside a Jenkins matrix is named `<job> cell`, since stage names must be unique. A list of combinations converts to axes plus exclusions where the target needs axes. Azure matrices that hold every combination of their values read back as axes. A GitHub matrix with both axes and `include` or `exclude` keeps the axes and notes the rest.

## Triggers and conditions

| Model | GitHub Actions | GitLab CI | CircleCI | Jenkins | Azure Pipelines |
|-------|----------------|-----------|----------|---------|-----------------|
| Push branches and tags | `on.push` | `workflow: rules` | Filters on every job | Note: set in the job configuration | `trigger` |
| Pull requests | `on.pull_request` | A `merge_request_event` rule | Note: set in the project | Note | `pr` |
| Schedule | `on.schedule` | Note: add a pipeline schedule | Note: add a scheduled pipeline | `triggers { cron(...) }` | `schedules` |
| Manual run | `workflow_dispatch` | A `web` rule | (always possible) | (always possible) | (always possible) |
| Job on branches | `if: github.ref == 'refs/heads/main'` | `rules: - if: $CI_COMMIT_BRANCH == "main"` | `filters.branches.only` | `when { branch 'main' }` | `condition: and(succeeded(), eq(...))` |
| Job on tags | `startsWith(github.ref, 'refs/tags/')` | `$CI_COMMIT_TAG` | Tag filter | `when { buildingTag() }` | `startsWith(variables['Build.SourceBranch'], 'refs/tags/')` |

Only branch and tag tests convert. Any other condition is listed in the notes and the job runs every time, so add the condition by hand. The same goes for step conditions other than "always" and "on failure". Jenkins `H` in a cron becomes `0`.

## What stays a note

| Source | Left out with a note |
|--------|---------------------|
| GitHub Actions | Marketplace actions other than the ones above, reusable workflows, `permissions`, `concurrency`, `environment`, `outputs`, path filters, `fail-fast` and `max-parallel` |
| GitLab CI | `include`, `extends`, `!reference`, `trigger` jobs, `when: manual`, complex `rules`, `except`, `environment`, `retry`, artifact `reports` and `expire_in` |
| CircleCI | Orbs and their steps, reusable `commands`, approvals (the jobs after them start on their own), workflows after the first, `persist_to_workspace`, `attach_workspace`, `resource_class`, `parallelism` and contexts |
| Jenkins | `script { }` blocks, plugin steps such as `junit`, `tools`, `parameters`, `input`, `when` conditions other than branch and tag tests and options other than `timeout` and `skipDefaultCheckout` |
| Azure Pipelines | Templates, `extends`, variable groups, deployment jobs, tasks other than the ones above, repository resources and stage conditions |
