"""Автономные проверки подготовки Docker, границ CLI и запросов DSM."""

import json
from pathlib import Path
from secrets import token_urlsafe
from unittest.mock import patch

import httpx
import pytest
from typer.testing import CliRunner

from syno_cli import (
    ConfigurationError,
    SynoDSM,
    prepare_container,
    prepare_project,
    validate_compose,
)
from syno_cli.commands.main import app
from syno_cli.deployment import parse_image
from syno_cli.models.deployment import MAX_FILE_BYTES
from tests.dsm import mock_settings, request_params

runner = CliRunner()
COMPOSE = """x-defaults: &common
  image: nginx
services:
  web:
    <<: *common
    ports: ['8080:80']
  worker:
    image: redis
"""
RUN = ["docker", "run", "-n", "web", "-i", "nginx"]


@pytest.mark.parametrize(
    ("image", "repo", "tag"),
    [
        ("nginx", "nginx", "latest"),
        ("registry.example:5000/org/web", "registry.example:5000/org/web", "latest"),
        ("registry.example:5000/org/web:1.2-alpine", "registry.example:5000/org/web", "1.2-alpine"),
        ("[::1]:5000/app:v2", "[::1]:5000/app", "v2"),
    ],
)
def test_registry(image: str, repo: str, tag: str) -> None:
    """Порт реестра остаётся частью адреса с тегом или без него."""
    ref = parse_image(image)
    assert (ref.repository, ref.tag) == (repo, tag)


@pytest.mark.parametrize(
    "image",
    [
        "",
        "/web",
        "web:",
        "web:t:2",
        "reg:65536/app",
        "reg:0/app",
        "https://reg/app",
        "user:pwd@host/app",
        "name with spaces",
    ],
)
def test_invalid_image(image: str) -> None:
    """Неверные ссылки отклоняются до авторизации."""
    with pytest.raises(ConfigurationError):
        parse_image(image)


@pytest.mark.parametrize(
    "args",
    [
        ["-p", "-1:80"],
        ["-p", "0:80"],
        ["-p", "80:65536"],
        ["-p", "80:80/sctp"],
        ["-p", "80:80/tcp", "-p", "80:81"],
        ["-v", "host:/data"],
        ["-v", "/nas:relative"],
        ["-v", "/nas/../file:/data"],
        ["-v", "/nas:/data", "-v", "/other:/data/"],
        ["-e", "missing"],
        ["-e", "bad-key=value"],
    ],
)
def test_bad_flags(args: list[str]) -> None:
    """Неверные привязки и переменные останавливают CLI до создания клиента."""
    with patch("syno_cli.commands.docker_cmd.create_client") as client:
        result = runner.invoke(app, [*RUN, *args, "-j"])
        client.assert_not_called()
    assert result.exit_code == 3 and not result.stdout, result.output
    assert json.loads(result.stderr)["error"] == "ConfigurationError"


@pytest.mark.parametrize(
    "content",
    [
        "",
        "[]",
        "services: [web]",
        "services: {}",
        "volumes: {}",
        "services: {bad name: {}}",
        "services: {web: 123}",
        "services: {web: {}, web: {}}",
        "services: {web: {image: a, image: b}}",
        "services: &loop {web: *loop}",
        "services: {web: !custom {}}",
        "services: {web: {}}\n---\nservices: {}",
        "services: [",
        "services: {web: {}}\x00",
    ],
)
def test_invalid_yaml(content: str) -> None:
    """Проверка отклоняет неоднозначный YAML, циклы и неверные структуры."""
    with pytest.raises(ConfigurationError):
        validate_compose(content)


def test_yaml_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    """Ограничение учитывает повторно используемые узлы YAML."""
    monkeypatch.setattr("syno_cli.compose._MAX_NODES", 3)
    with pytest.raises(ConfigurationError, match="узлов"):
        validate_compose(COMPOSE)


@pytest.mark.parametrize(
    "text", ["NO_VALUE", "BAD KEY=1", "KEY=first\nKEY=second", 'KEY="unfinished', "KEY=\x00"]
)
def test_bad_env(text: str) -> None:
    """Ошибки синтаксиса и повторы в .env прерывают подготовку."""
    with pytest.raises(ConfigurationError):
        prepare_container("web", "nginx", env_content=text)


def test_safe_plans(monkeypatch: pytest.MonkeyPatch) -> None:
    """Значения не попадают в repr и JSON. Локальное окружение не подставляется."""
    secret = token_urlsafe()
    monkeypatch.setenv("PRIVATE", secret)
    env = 'KEY="a=b"\nLITERAL=${PRIVATE}\nEMPTY=\n'
    run = prepare_container("worker", "redis", env_vars=[f"KEY={secret}"], env_content=env)
    project = prepare_project("stack", COMPOSE + f"# {secret}", f"KEY={secret}")
    assert [v.value for v in run.env_variables] == [secret, "${PRIVATE}", ""]
    assert project.services == ("web", "worker")
    for plan in (run, project):
        assert secret not in repr(plan) + plan.model_dump_json()


@pytest.mark.parametrize(
    "data", [b"\xff", b"key=" + b"a" * MAX_FILE_BYTES, None], ids=["encoding", "size", "missing"]
)
def test_bad_env_file(tmp_path: Path, data: bytes | None) -> None:
    """Указанный файл нельзя игнорировать даже при рабочем Compose."""
    env = tmp_path / ".env"
    if data is not None:
        env.write_bytes(data)
    compose = tmp_path / "compose.yaml"
    compose.write_text(COMPOSE)
    with patch("syno_cli.commands.docker_cmd.create_client") as client:
        for args in (RUN, ["docker", "compose", "up", "stack", str(compose)]):
            result = runner.invoke(app, [*args, "--env-file", str(env), "-j"])
            assert result.exit_code == 3 and not result.stdout
        client.assert_not_called()


def test_local_cli(tmp_path: Path) -> None:
    """Предпросмотр и проверка работают без профиля и не раскрывают секреты."""
    secret = token_urlsafe()
    env = tmp_path / ".env"
    env.write_text(f"TOKEN={secret}")
    source = tmp_path / "compose.yaml"
    source.write_text(COMPOSE + f"# {secret}", encoding="utf-8-sig")
    commands = [
        (["docker", "pull", "registry:5000/app:dev", "--dry-run"], "registry:5000/app"),
        (
            [*RUN, "--env-file", str(env), "-p", "53:53/udp", "-v", "/nas:/data", "--dry-run"],
            "TOKEN",
        ),
        (["docker", "compose", "validate", str(source), "--env-file", str(env)], "worker"),
        (
            [
                "docker",
                "compose",
                "up",
                "stack",
                str(source),
                "-e",
                str(env),
                "-p",
                "/volume1/app",
                "--dry-run",
            ],
            "worker",
        ),
    ]
    with patch("syno_cli.commands.docker_cmd.create_client") as client:
        for args, expected in commands:
            for flags in ([], ["-j"]):
                result = runner.invoke(app, [*args, *flags])
                assert result.exit_code == 0 and expected in result.stdout, result.output
                assert secret not in result.output
                if flags and "--dry-run" in args:
                    assert json.loads(result.stdout)["dry_run"] is True
        client.assert_not_called()


def test_bad_yaml_is_private(tmp_path: Path) -> None:
    """Контекст строки ошибки YAML не должен попадать в сообщение."""
    secret = token_urlsafe()
    path = tmp_path / "compose.yml"
    path.write_text(f"services: [ {secret}")
    result = runner.invoke(app, ["docker", "compose", "validate", str(path), "-j"])
    assert result.exit_code == 3 and secret not in result.output


@pytest.mark.parametrize("newline", ["\n", "\r\n"], ids=["lf", "crlf"])
def test_cli_wire_format(tmp_path: Path, newline: str) -> None:
    """Форма POST сохраняет переводы строк Compose и .env независимо от ОС."""
    secret = token_urlsafe()
    env_content = f"KEY={secret}{newline}MODE=default"
    compose_content = COMPOSE.replace("\n", newline)
    env = tmp_path / ".env"
    env.write_bytes(env_content.encode("utf-8"))
    source = tmp_path / "compose.yml"
    source.write_bytes(compose_content.encode("utf-8"))
    requests: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            200,
            json={
                "success": True,
                "data": {"task_id": 17, "content": secret, "env_variables": [secret]},
            },
        )

    def factory() -> SynoDSM:
        nas = SynoDSM(
            settings=mock_settings(tmp_path / "session"), transport=httpx.MockTransport(respond)
        )
        nas.base.sid = token_urlsafe()
        nas.base.api_map = {"SYNO.Docker.Container": {}}
        return nas

    with patch("syno_cli.commands.docker_cmd.create_client", side_effect=factory):
        for command in (
            [*RUN, "-e", "MODE=prod", "-p", "53:53/udp", "-p", "53:53"],
            ["docker", "compose", "up", "stack", str(source), "-p", "/nas/app"],
        ):
            result = runner.invoke(app, [*command, "--env-file", str(env), "-j"])
            assert result.exit_code == 0 and secret not in result.output
            assert json.loads(result.stdout) == {"task_id": 17}
    assert all(r.method == "POST" and secret not in str(r.url) for r in requests)
    run, project = map(request_params, requests)
    assert run["method"] == "create" and project["method"] == "build"
    assert json.loads(run["env_variables"]) == [
        {"key": "KEY", "value": secret},
        {"key": "MODE", "value": "prod"},
    ]
    assert [p["protocol"] for p in json.loads(run["port_bindings"])] == ["udp", "tcp"]
    assert project["share_path"] == "/nas/app"
    assert project["content"] == compose_content
    assert project["env_content"] == env_content


@pytest.mark.parametrize(
    "fields", ["{}", "{image: []}", "{image: ''}", "{ports: 80}", "{volumes: /nas}"]
)
def test_service_fields(fields: str) -> None:
    """Проверяет базовую форму настроек сервиса без подстановки переменных."""
    with pytest.raises(ConfigurationError):
        validate_compose(f"services: {{app: {fields}}}")


def test_pinned_image() -> None:
    """Контейнер может ссылаться на точный SHA-256 образа."""
    image = "registry:5000/web@sha256:" + "a" * 64
    assert prepare_container("web", image).image == image
    with pytest.raises(ConfigurationError):
        prepare_container("web", "app@sha256:123")


def test_invalid_sdk_inputs() -> None:
    """Некорректные имена, пути и тексты не доходят до DSM."""
    with pytest.raises(ConfigurationError):
        prepare_container("-web", "nginx")
    with pytest.raises(ConfigurationError):
        prepare_project("Upper", COMPOSE)
    with pytest.raises(ConfigurationError):
        prepare_project("web", COMPOSE, share_path="relative")
    with pytest.raises(ConfigurationError):
        validate_compose("\ud800")
    with pytest.raises(ConfigurationError):
        prepare_container("web", "nginx", volumes=["/a:/data", "/b:/./data"])
