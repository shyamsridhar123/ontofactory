from pathlib import Path

import pytest

from ontofactory import config
from ontofactory.config import Config, ConfigError, from_dict, load_config, load_operator_env

LARKSPUR = """
[project]
name = "larkspur-erp"
github = "shyamsridhar123/larkspur-erp"
app_package = "larkspur"
default_branch = "main"

[ontology]
doctype_sources = ["larkspur", ".ontofactory/upstream/erpnext"]
modules = ["Selling", "Accounts"]
code_paths = ["larkspur"]
graph_paths = ["graphify-out/graph.json"]

[router]
backend = "local"
act_threshold = 0.75
noul_yes = 1
noul_no = 0

[pdd]
specs_dir = "specs"
max_fix_attempts = 2

[engine]
command = "claude"
model = "claude-opus-5-5"
max_turns = 40

[deploy]
command = "bash sandbox/deploy.sh"

[smoke]
command = "python tests/smoke/run.py {item}"

[approval]
approver = "sandbox-operator (simulated Larkspur approver)"
"""


def write(repo: Path, text: str) -> Path:
    (repo / ".ontofactory").mkdir(parents=True, exist_ok=True)
    (repo / ".ontofactory" / "config.toml").write_text(text, encoding="utf-8")
    return repo


def test_missing_file_gives_defaults_named_after_the_repo(tmp_path):
    repo = tmp_path / "acme-erp"
    repo.mkdir()
    config = load_config(repo)
    assert config.project.name == "acme-erp"
    assert config.project.default_branch == "main"
    assert (config.router.backend, config.router.act_threshold, config.router.noul_yes, config.router.noul_no) == (
        "auto", 0.70, 0.80, 0.20)
    assert (config.pdd.specs_dir, config.pdd.max_fix_attempts) == ("specs", 3)
    assert config.engine.command == "claude" and config.engine.max_turns >= 1
    assert config.deploy.command == config.smoke.command == config.approval.approver == ""


def test_full_file_loads_every_section(tmp_path):
    config = load_config(write(tmp_path, LARKSPUR))
    assert config.project.github == "shyamsridhar123/larkspur-erp"
    assert config.project.app_package == "larkspur"
    assert config.ontology.settings == {"doctype_sources": ["larkspur", ".ontofactory/upstream/erpnext"],
                                        "modules": ["Selling", "Accounts"]}
    assert config.ontology.graph_paths == ["graphify-out/graph.json"]
    assert config.router.noul_yes == 1.0 and isinstance(config.router.noul_yes, float)  # TOML int widened
    assert config.router.act_threshold == 0.75
    assert config.pdd.max_fix_attempts == 2
    assert config.engine.model == "claude-opus-5-5"
    assert config.deploy.command == "bash sandbox/deploy.sh"
    assert config.smoke.command.endswith("{item}")
    assert config.approval.approver.startswith("sandbox-operator")


def test_unknown_section_is_rejected_with_the_allowed_names(tmp_path):
    with pytest.raises(ConfigError, match=r"unknown section \[tool\].*approval.*smoke"):
        load_config(write(tmp_path, "[tool]\ngraphify = 'x'\n"))


def test_unknown_key_is_rejected_with_section_and_allowed_keys(tmp_path):
    with pytest.raises(ConfigError, match=r"\[pdd\]: unknown key 'max_fix_attempt'.*max_fix_attempts.*specs_dir"):
        load_config(write(tmp_path, "[pdd]\nmax_fix_attempt = 2\n"))


@pytest.mark.parametrize("toml, message", [
    ("[pdd]\nmax_fix_attempts = '3'\n", "expected an integer"),
    ("[engine]\nmax_turns = true\n", "expected an integer"),
    ("[router]\nact_threshold = 'high'\n", "expected a number"),
    ("[ontology]\nmodules = 'Selling'\n", "expected a list of strings"),
    ("[ontology]\nmodules = ['Selling', 3]\n", "expected a list of strings"),
    ("[deploy]\ncommand = ['bash', 'x']\n", "expected a string"),
    ("[crew]\nrepository = 3\n", "expected a string"),
    ("project = 'x'\n", r"\[project\] must be a table"),
])
def test_wrong_types_are_rejected(tmp_path, toml, message):
    with pytest.raises(ConfigError, match=message):
        load_config(write(tmp_path, toml))


@pytest.mark.parametrize("router, message", [
    ({"backend": "gpt"}, "backend must be one of auto, local, md1, rule"),
    ({"act_threshold": 0.0}, "act_threshold"),
    ({"noul_yes": 0.3, "noul_no": 0.5}, "noul_no < noul_yes"),
    ({"noul_yes": 1.2}, "noul_no < noul_yes <= 1"),
])
def test_out_of_range_router_settings_are_rejected(router, message):
    with pytest.raises(ConfigError, match=message):
        from_dict({"router": router})


def test_negative_fix_attempts_and_empty_branch_are_rejected():
    with pytest.raises(ConfigError, match="max_fix_attempts must be >= 0"):
        from_dict({"pdd": {"max_fix_attempts": -1}})
    with pytest.raises(ConfigError, match="default_branch must not be empty"):
        from_dict({"project": {"default_branch": ""}})


def test_the_gateways_prices_are_four_numbers_of_at_least_zero():
    """[engine] usd_per_mtok: US dollars per million tokens of input, cache write, cache read and output."""
    assert from_dict({"engine": {"usd_per_mtok": [5, 6.25, 0.5, 25]}}).engine.usd_per_mtok == (5.0, 6.25, 0.5, 25.0)
    assert from_dict({}).engine.usd_per_mtok == ()
    for bad in ([5, 25], [5, 6.25, 0.5, -1], ["5", 6.25, 0.5, 25], "5,6.25,0.5,25"):
        with pytest.raises(ConfigError, match="usd_per_mtok"):
            from_dict({"engine": {"usd_per_mtok": bad}})


def test_invalid_toml_names_the_file(tmp_path):
    with pytest.raises(ConfigError, match="config.toml"):
        load_config(write(tmp_path, "[project\n"))


def test_defaults_are_not_shared_between_configs():
    a, b = Config(), Config()
    a.ontology.code_paths.append("app")
    a.ontology.settings["modules"] = ["Selling"]
    assert b.ontology.code_paths == [] and b.ontology.settings == {}


def test_relative_tool_paths_are_repo_relative_and_bare_names_stay_for_path(tmp_path, monkeypatch):
    repo = write(tmp_path / "repo", '[tools]\ncrosshair = "tools/crosshair.exe"\ngraphify = "graphify"\n')
    monkeypatch.chdir(tmp_path)  # the command runs from somewhere else
    config = load_config(repo)
    assert Path(config.tools.crosshair) == (repo / "tools" / "crosshair.exe").resolve()
    assert config.tools.graphify == "graphify"


def test_rules_table_sets_each_check_rules_mode_and_money_fields_load(tmp_path):
    """[rules] holds one mode per `ontofactory check` rule (gates/MISSION.md, "Live configuration"); a rule it does not
    list runs in shadow. R-MONEY reads [ontology] money_fields beside the Currency and Percent fields."""
    config = load_config(write(tmp_path, '[rules]\nB1 = "block"\n"R-COPY" = "off"\n\n'
                                         '[ontology]\nmoney_fields = ["Sales Order.additional_discount_percentage"]\n'))
    assert config.rules == {"B1": "block", "R-COPY": "off"}
    assert (config.mode("B1"), config.mode("R-COPY"), config.mode("B2")) == ("block", "off", "shadow")
    assert config.ontology.money_fields == ["Sales Order.additional_discount_percentage"]
    assert Config().rules == {}
    with pytest.raises(ConfigError, match=r"\[rules\]: unknown rule 'B4'; expected one of router-escalation, "
                                          r"router-downgrade, strictest-path-abstention, B1, B2, B3, R-COPY"):
        from_dict({"rules": {"B4": "shadow"}})
    with pytest.raises(ConfigError, match=r"\[rules\] B2: expected one of block, shadow, off, got 'soft'"):
        from_dict({"rules": {"B2": "soft"}})


# the 11 rule ids of the protocol block, in gates/mission_gate.py's order: check 6 compares each with [rules]
PROTOCOL_RULES = ("router-escalation", "router-downgrade", "strictest-path-abstention", "B1", "B2", "B3", "R-COPY",
                  "R-MONEY", "R-ACCESS", "R-GUARD", "brief-impact")


def test_rules_table_takes_all_eleven_protocol_rules_and_each_has_a_default_mode(tmp_path):
    """Check 6 wants one key per protocol rule in larkspur-erp's [rules]. The lane policy's escalations and the brief
    act unless [rules] says otherwise, as phase 2 built them; the router downgrade and the check rules only log."""
    from ontofactory.config import RULES

    assert RULES == PROTOCOL_RULES
    table = "".join(f'"{rule}" = "{mode}"\n' for rule, mode in zip(PROTOCOL_RULES, ("shadow", "block", "off") * 4))
    config = load_config(write(tmp_path, f"[rules]\n{table}"))
    assert config.rules == dict(zip(PROTOCOL_RULES, ("shadow", "block", "off") * 4))
    assert {rule: Config().mode(rule) for rule in PROTOCOL_RULES} == {
        "router-escalation": "block", "router-downgrade": "shadow", "strictest-path-abstention": "block",
        **dict.fromkeys(PROTOCOL_RULES[3:10], "shadow"), "brief-impact": "block"}


def test_rules_table_takes_the_diff_reviewers_mode_which_is_no_protocol_rule(tmp_path):
    """[rules] review-diff (#59) sets the mode of the diff reviewer after verify's checks. It starts in shadow, where
    its verdict is logged and changes nothing. It is no rule of the protocol block and no `ontofactory check` rule, so
    the 11 ids that check 6 compares stay as they are."""
    from ontofactory.config import CHECK_RULES, DEFAULT_MODES, REVIEW_DIFF, RULES

    assert REVIEW_DIFF == "review-diff" and REVIEW_DIFF not in RULES and REVIEW_DIFF not in CHECK_RULES
    assert Config().mode(REVIEW_DIFF) == "shadow" and set(DEFAULT_MODES) == {*RULES, REVIEW_DIFF}
    for mode in ("block", "shadow", "off"):
        config = load_config(write(tmp_path, f'[rules]\nreview-diff = "{mode}"\nB1 = "block"\n'))
        assert (config.mode(REVIEW_DIFF), config.mode("B1")) == (mode, "block")
    with pytest.raises(ConfigError, match=r"\[rules\] review-diff: expected one of block, shadow, off, got 'on'"):
        from_dict({"rules": {"review-diff": "on"}})
    with pytest.raises(ConfigError, match=r"\[rules\]: unknown rule 'review_diff'; expected one of .*, review-diff$"):
        from_dict({"rules": {"review_diff": "shadow"}})


def test_tests_approval_and_protected_path_keys_load(tmp_path):
    config = load_config(write(tmp_path, (
        '[tests]\ncommand = "bash sandbox/test-app.sh"\n'
        'trusted_command = "bash sandbox/test-app.sh --module {module} --test {name}"\n'
        'reset_command = "bash sandbox/test-app.sh --drop"\n'
        '[approval]\ncard_approvers = ["sandbox-operator"]\n'
        '[project]\nprotected_paths = ["sandbox/", "tests/smoke/run.py"]\n')))
    assert config.tests.command == "bash sandbox/test-app.sh" and "{module}" in config.tests.trusted_command
    assert config.tests.reset_command == "bash sandbox/test-app.sh --drop" and from_dict({}).tests.reset_command == ""
    assert config.approval.card_approvers == ["sandbox-operator"]
    assert config.project.protected_paths == ["sandbox/", "tests/smoke/run.py"]


def test_adapter_keys_load_into_settings_and_other_unknown_keys_still_fail(tmp_path):
    """[ontology] keeps its own keys; a key an adapter owns goes into settings, and setting it enables that adapter
    (SPEC section 5.4). adapters names adapters that exist."""
    config = load_config(write(tmp_path, (
        '[ontology]\nadapters = ["frappe"]\nframework_packages = ["djmoney"]\n'
        'access_calls = ["users.permissions.check_user_role"]\nmodules = ["Selling"]\ncode_paths = ["app"]\n')))
    assert config.ontology.adapters == ["frappe"] and config.ontology.framework_packages == ["djmoney"]
    assert config.ontology.access_calls == ["users.permissions.check_user_role"]
    assert config.ontology.settings == {"modules": ["Selling"]} and config.ontology.code_paths == ["app"]
    with pytest.raises(ConfigError, match=r"\[ontology\]: unknown key 'doctype_source'; expected one of .*"
                                          r"access_calls.*doctype_sources.*modules"):
        from_dict({"ontology": {"doctype_source": ["x"]}})
    with pytest.raises(ConfigError, match=r"\[ontology\] modules: expected a list of strings"):
        from_dict({"ontology": {"modules": "Selling"}})
    with pytest.raises(ConfigError, match=r"\[ontology\] adapters: no adapter 'odoo'; expected one of .*frappe"):
        from_dict({"ontology": {"adapters": ["odoo"]}})
    with pytest.raises(ConfigError, match="unknown key 'settings'"):
        from_dict({"ontology": {"settings": {}}})


def test_the_check_cell_needs_the_app_because_only_an_app_posts_check_runs(tmp_path):
    config = load_config(write(tmp_path, '[project]\ngithub_app = true\n[ci]\ncommand = "bash sandbox/test-app.sh"\n'))
    assert config.project.github_app is True and config.ci.command == "bash sandbox/test-app.sh"
    assert Config().project.github_app is False and Config().ci.command == ""
    with pytest.raises(ConfigError, match=r"\[ci\] command needs \[project\] github_app = true"):
        from_dict({"ci": {"command": "bash sandbox/test-app.sh"}})
    with pytest.raises(ConfigError, match="expected true or false"):
        from_dict({"project": {"github_app": "yes"}})


def test_the_operator_env_sets_only_what_the_environment_lacks(monkeypatch, tmp_path):
    env = {"ONTOFACTORY_T_SET": "shell"}
    monkeypatch.setattr(config.os, "environ", env)
    path = tmp_path / "operator.env"
    path.write_text("# the operator's variables\nONTOFACTORY_T_A=one\n ONTOFACTORY_T_B = two=2 \nnot a line\nlower=x\n"
                    "ONTOFACTORY_T_SET=file\n", encoding="utf-8")
    assert load_operator_env(path) == ["ONTOFACTORY_T_A", "ONTOFACTORY_T_B"]
    assert env == {"ONTOFACTORY_T_SET": "shell", "ONTOFACTORY_T_A": "one", "ONTOFACTORY_T_B": "two=2"}
    assert load_operator_env(tmp_path / "missing.env") == []


def test_a_price_or_day_cap_that_is_not_finite_is_refused():
    """TOML has nan and inf. A nan price or day cap never compares as reached, so neither the gateway nor the shift
    would ever stop."""
    for prices in ([5, float("nan"), 0.5, 25], [5, 6.25, 0.5, float("inf")]):
        with pytest.raises(ConfigError, match="usd_per_mtok"):
            from_dict({"engine": {"usd_per_mtok": prices}})
    for cap in (float("nan"), float("inf")):
        with pytest.raises(ConfigError, match="day_cap_usd"):
            from_dict({"engine": {"day_cap_usd": cap}})


def test_per_role_models_that_leave_a_role_with_no_model_are_refused():
    """With [engine] model empty, a role that [engine] models leaves out would have no model, and its first call would
    stop the run after the other roles had spent. The config refuses that when it loads (#39)."""
    with pytest.raises(ConfigError, match=r"\[engine\] models leaves out .*implement.*set \[engine\] model"):
        from_dict({"engine": {"models": {"plan": "example-planner"}}})
    assert from_dict({"engine": {"model": "example-default", "models": {"plan": "example-planner"}}}).engine.models


def test_crew_repository_is_empty_by_default_and_loads_when_set(tmp_path):
    """[crew] repository is the name of this repository on the local Gitea server. Empty, the default, means off."""
    assert Config().crew.repository == load_config(tmp_path).crew.repository == ""
    config = load_config(write(tmp_path, '[engine]\ncell = true\n\n[crew]\nrepository = "larkspur-erp"\n'))
    assert config.crew.repository == "larkspur-erp"


def test_crew_refuses_an_unknown_key(tmp_path):
    """repository is the only key of the section. The server's URL is a constant of the client."""
    with pytest.raises(ConfigError, match=r"\[crew\]: unknown key 'url'; expected one of repository$"):
        load_config(write(tmp_path, '[crew]\nurl = "http://127.0.0.1:3900"\n'))


def test_crew_repository_must_be_a_repository_name(tmp_path):
    """The name goes into a URL path on the local Gitea server. It holds ASCII letters, digits, '.', '_' and '-' only,
    it starts with no '.' and no '-', and it has at most 100 characters."""
    # the last name ends in a line break, in the form that TOML writes it
    for name in ("a/b", "..", "-x", "larkspur erp", "a" * 101, "larksp\u00fcr", "larkspur-erp\\n"):
        with pytest.raises(ConfigError, match=r"\[crew\] repository must be a repository name of at most 100 letters, "
                                              r"digits, '\.', '_' and '-' that starts with no '\.' and no '-'"):
            load_config(write(tmp_path, f'[engine]\ncell = true\n\n[crew]\nrepository = "{name}"\n'))
    for name in ("_Larkspur.erp-2", "a" * 100):
        config = load_config(write(tmp_path, f'[engine]\ncell = true\n\n[crew]\nrepository = "{name}"\n'))
        assert config.crew.repository == name


def test_crew_repository_needs_the_agent_cell(tmp_path):
    """Outside the agent cell an agent runs on the host, where the Gitea role token files are. [engine] cell is false
    by default, so a file with no [engine] table is refused too."""
    for engine in ("", "[engine]\ncell = false\n\n"):
        with pytest.raises(ConfigError, match=r"\[crew\] repository needs \[engine\] cell = true"):
            load_config(write(tmp_path, f'{engine}[crew]\nrepository = "larkspur-erp"\n'))
    config = load_config(write(tmp_path, '[engine]\ncell = true\n\n[crew]\nrepository = "larkspur-erp"\n'))
    assert config.crew.repository == "larkspur-erp"


def test_no_test_gets_the_operators_gitea_folder_and_the_digest_file_follows_the_folder():
    """tests/conftest.py points config.GITEA_DIR away from the operator's folder, where tools/gitea_setup.py saves the
    role token files. gitea_digests reads the folder at each call, so the digest file moves with it."""
    assert config.GITEA_DIR != Path.home() / ".ontofactory" / "gitea"
    assert config.gitea_digests() == config.GITEA_DIR / "token-digests"
