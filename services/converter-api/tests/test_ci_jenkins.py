"""Jenkins: the Groovy reader, the parser and the renderer branches the fixtures do not reach."""

from __future__ import annotations

import pytest

from converters.ci.constants import ALWAYS, CHECKOUT, FAILURE, MACOS, RUN, UPLOAD, WINDOWS
from converters.ci.convert import convert_pipeline
from converters.ci.errors import CiError
from converters.ci.groovy import GroovyLexer, GroovyParser, first_word
from converters.ci.models import (
    GroovyString,
    GroovyWord,
    Job,
    Matrix,
    Pipeline,
    Service,
    Step,
    Triggers,
)
from converters.ci.notes import Notes
from converters.ci.parsers.jenkins import JenkinsParser
from converters.ci.renderers.jenkins import JenkinsRenderer
from converters.ci.tokens import token
from tests.ci_helpers import with_shell

EDGES = r"""@Library('shared') _
import groovy.json.JsonSlurper
/* A pipeline
   with every part the converter reads. */
pipeline {
    agent none
    parameters { string(name: 'TARGET', defaultValue: 'dev') }
    triggers {
        cron('15 3 * * *')
        pollSCM('H/5 * * * *')
    }
    environment {
        IMAGE = "app:${env.BUILD_NUMBER}"
        PRICE = "\$5 ${params.TARGET}"
        withCredentials([string(credentialsId: 'x', variable: 'X')]) {}
    }
    options {
        skipDefaultCheckout()
        timeout(time: 'soon')
        disableConcurrentBuilds()
        LEVEL = 1
    }
    stages {
        stage('Prepare') {
            agent { label 'windows' }
            tools { jdk 'jdk17' }
            options {
                timeout(time: 90, unit: 'SECONDS')
                skipDefaultCheckout()
                retry(2)
            }
            when {
                anyOf {
                    branch 'main'
                    branch 'release'
                }
            }
            steps {
                checkout scm
                checkout scm
                bat(script: 'build.cmd', label: 'Build', returnStatus: true)
                echo "It's ${env.IMAGE}"
                withEnv(['A=1', "B=${env.IMAGE}"]) {
                    dir('sub') {
                        pwsh 'Get-Item .'
                    }
                }
                catchError(buildResult: 'SUCCESS') {
                    sh 'flaky'
                }
                timeout(time: 5) {
                    sh 'slow'
                }
                checkout([$class: 'GitSCM'])
                X = 1
                junit 'a.xml'
            }
            post {
                success { echo 'ok' }
                unstable { echo 'meh' }
            }
        }
        stage('Nested') {
            stages {
                stage('One') {
                    agent { docker 'alpine:3' }
                    steps { sh 'one' }
                }
                stage('Two') {
                    agent { node { label 'mac' } }
                    when { buildingTag() }
                    steps { sh 'two' }
                }
            }
        }
        stage('Matrix') {
            matrix {
                agent { label 'linux' }
                axes {
                    axis {
                        name 'OS'
                        values 'a', 'b'
                    }
                    axis {
                        name 'ARCH'
                        values 'x', 'y'
                    }
                }
                excludes {
                    exclude {
                        axis {
                            name 'OS'
                            values 'a'
                        }
                        axis {
                            name 'ARCH'
                            values 'y'
                        }
                    }
                }
                stages {
                    stage('Inner') {
                        agent { docker { image "img:${OS}"; args '-v /tmp:/tmp' } }
                        environment { LEVEL = 'inner' }
                        steps { sh 'echo $OS-$ARCH' }
                        post { always { archiveArtifacts artifacts: 'a.txt, b.txt' } }
                    }
                }
            }
        }
        stage('Conditions') {
            agent { kubernetes { yaml 'pod.yaml' } }
            when { branch 'main'; environment name: 'X', value: 'y' }
            steps { sh 'c' }
        }
        stage('Both') {
            when {
                branch 'main'
                buildingTag()
            }
            steps { sh 'both' }
        }
    }
    post {
        cleanup { sh 'rm -rf tmp' }
    }
}
"""


def parse(text):
    notes = Notes()
    return JenkinsParser(notes).parse(text), notes.items


def test_parser_reads_every_supported_part_and_notes_the_rest():
    pipeline, notes = parse(EDGES)
    assert pipeline.triggers.schedules == ["15 3 * * *"]
    assert pipeline.env == {
        "IMAGE": f"app:{token('builtin', 'run_number')}",
        "PRICE": "$5 ${params.TARGET}",
    }
    prepare, one, two, matrix, conditions, both = pipeline.jobs
    assert prepare.runner == WINDOWS and prepare.timeout_minutes == 2
    assert prepare.branches == ["main", "release"] and prepare.allow_failure
    assert [step.kind for step in prepare.steps] == [CHECKOUT] + [RUN] * 6
    build, echo, pwsh, flaky, slow, ok = prepare.steps[1:]
    assert build.shell == "cmd" and build.name == "Build" and build.command == "build.cmd"
    assert echo.command == "echo 'It'\\''s ${IMAGE}'"
    assert pwsh.shell == "pwsh" and pwsh.working_directory == "sub"
    assert pwsh.env == {"A": "1", "B": token("var", "IMAGE")}
    assert ok.command == "echo 'ok'" and ok.when == ""
    assert one.needs == ["prepare"] and one.image == "alpine:3" and two.needs == ["one"]
    assert two.runner == MACOS and two.tags_only
    assert matrix.matrix == Matrix(
        combos=[{"OS": "a", "ARCH": "x"}, {"OS": "b", "ARCH": "x"}, {"OS": "b", "ARCH": "y"}]
    )
    assert matrix.image == f"img:{token('matrix', 'OS')}" and matrix.env == {"LEVEL": "inner"}
    assert matrix.steps[0].command == f"echo {token('matrix', 'OS')}-{token('matrix', 'ARCH')}"
    assert matrix.steps[1].kind == UPLOAD and matrix.steps[1].paths == ["a.txt", "b.txt"]
    assert matrix.steps[1].when == ALWAYS
    assert conditions.branches == [] and both.branches == ["main"]
    assert both.steps[-1].command == "rm -rf tmp" and both.steps[-1].when == ALWAYS
    assert all(job.timeout_minutes in (None, 2) for job in pipeline.jobs)
    assert notes == [
        "The @Library and import lines were left out.",
        "The timeout 'soon' did not convert.",
        "The option 'disableConcurrentBuilds' was left out.",
        "The parameters section of the pipeline was left out.",
        "The trigger 'pollSCM' was left out.",
        "The Groovy expression '${params.TARGET}' was kept as written.",
        "The environment entry 'withCredentials' was left out.",
        "The option 'retry' was left out.",
        "The tools section of stage 'Prepare' was left out.",
        "The bat option 'returnStatus' in stage 'Prepare' was left out.",
        "The timeout block in stage 'Prepare' was left out; its steps converted.",
        "A custom checkout in stage 'Prepare' was left out.",
        "The assignment to X in stage 'Prepare' was left out.",
        "The Jenkins step 'junit' in stage 'Prepare' has no equivalent and was left out.",
        "The post condition 'unstable' of stage 'Prepare' was left out.",
        "The docker agent options of stage 'Matrix' were left out.",
        "The agent of stage 'Conditions' did not convert. It runs on any agent.",
        "Stage 'Conditions' has a when condition 'environment', which did not convert. The job "
        "now runs every time: add the condition by hand.",
        "Stage 'Both' needs all of its when conditions. The result runs it when any of them holds.",
        "The post block of the pipeline was added to job 'Both'. It runs only when that job runs.",
    ]


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("node {\n  sh 'make'\n}\n", "Only declarative Jenkinsfiles convert"),
        ("", "Only declarative Jenkinsfiles convert"),
        ("pipeline {\n}\nstage('x') {}\n", "one pipeline { } block"),
        ("pipeline\n", "one pipeline { } block"),
        ("pipeline {\n  agent any\n}\n", "needs a stages block"),
        ("pipeline {\n  stages {\n    sh 'x'\n  }\n}\n", "may hold only stage blocks"),
        ("pipeline {\n  stages {\n", "ends inside a block"),
        ("pipeline {\n  x = 'a\n}\n", "string that does not end"),
        ("pipeline {\n  /* open\n", "comment that does not end"),
        ("pipeline {\n  def x = 1\n}\n", "'=' where this converter does not expect it"),
        ("pipeline {\n  (x)\n}\n", "'(' where"),
        ("pipeline {\n  agent(\n}\n", "a line break where"),
        ("pipeline {\n  sh 'a' 'b'\n}\n", "'b' where"),
        ("pipeline {\n  x(a: 1 b)\n}\n", "'b' where"),
        ("pipeline {" + " a {" * 45 + "}" * 46, "nests blocks more than 40"),
        ("pipeline {\n  x(" + "[" * 45 + "]" * 45 + ")\n}\n", "nests values more than 40"),
    ],
)
def test_errors(text, message):
    with pytest.raises(CiError) as caught:
        JenkinsParser(Notes()).parse(text)
    assert message in caught.value.message


def test_error_positions():
    with pytest.raises(CiError) as caught:
        GroovyParser("pipeline {\n  stages {\n    ) \n").parse()
    assert (caught.value.line, caught.value.column) == (3, 5)


def test_lexer_and_values():
    text = "a '''x\\ny''', \"q\\$ \\\"z\\\"\", [k: 1, 'l': two], [] /* c */ // end\n"
    tokens = GroovyLexer(text).tokens()
    assert [token.kind for token in tokens][:4] == ["word", "string", "punct", "string"]
    assert tokens[1].value == "x\ny" and tokens[3].value == 'q\ue000 "z"'
    [call] = GroovyParser(text).parse()
    assert call.args[0] == GroovyString("x\ny") and call.args[2] == {
        "k": GroovyWord("1"),
        "l": GroovyWord("two"),
    }
    assert call.args[3] == []
    assert first_word("// only a comment\n") == ""
    raw = GroovyParser("script { if (a) { b() } }").parse()[0]
    assert raw.raw == "if (a) { b() }"


def test_renderer_branches():
    tagged = Job(id="tag", tags_only=True, runner=MACOS, timeout_minutes=5)
    tagged.services = [Service("db", "postgres")]
    tagged.steps = [Step(kind="cache"), Step(kind="download", artifact="a"), Step(kind=CHECKOUT)]
    labelled = Job(id="label", runner_label="gpu,big", branches=["a", "b"])
    labelled.steps = [with_shell(Step(kind=RUN, command="x", when=FAILURE), "python")]
    combos = Job(id="combos", matrix=Matrix(combos=[{"A": "1", "B": "x"}, {"A": "2", "B": "y"}]))
    pipeline = Pipeline(triggers=Triggers(pull_request=True), jobs=[tagged, labelled, combos])
    notes = Notes()
    text = JenkinsRenderer(notes).render(pipeline)
    assert "buildingTag()" in text and "anyOf {" in text and "excludes {" in text
    assert "agent { label 'macos' }" in text and "agent { label 'gpu' }" in text
    assert "echo 'Nothing to run'" in text
    assert "timeout(time: 5, unit: 'MINUTES')" in text
    assert "failure {\n" in text
    assert notes.items == [
        "Jenkins picks the branches, tags and pull requests to build in the job configuration. "
        "Set them there.",
        "Jenkins cannot run a matrix stage in a parallel block, so the jobs tag, label, combos "
        "run one after another.",
        "Job 'tag' needs the services db. Jenkins has no services: start them in the agent or "
        "with the Docker Pipeline plugin.",
        "Job 'tag' runs on agents with the label macos. Check the label.",
        "Jenkins has no built-in cache: the cache of job 'tag' was left out.",
        "Job 'tag' downloads the artifact a. Use the Copy Artifact plugin or a shared workspace.",
        "Job 'label' runs on agents with the label gpu. Check the label.",
        "Job 'label' runs 'x' with python. Jenkins runs it with sh: check the command.",
    ]
    again, _ = parse(text)
    assert [job.id for job in again.jobs] == ["tag", "label", "combos"]


def test_scripted_pipeline_error_through_the_converter():
    with pytest.raises(CiError, match="must start with pipeline"):
        convert_pipeline("node { sh 'make' }", "jenkins", "github")


def test_timeout_units():
    pipeline, _ = parse(
        "pipeline {\n  agent any\n  options { timeout(time: 2, unit: 'HOURS') }\n"
        "  stages { stage('a') { steps { sh 'x' } } }\n}\n"
    )
    assert pipeline.jobs[0].timeout_minutes == 120 and pipeline.jobs[0].steps[0].kind == CHECKOUT
    assert FAILURE != ALWAYS
