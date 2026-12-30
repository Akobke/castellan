import subprocess

import pytest

from castellan.skills import SkillError

TOOL = [{"name": "greet", "description": "Say hi", "script": "scripts/greet.sh", "parameters": {"type": "object", "properties": {"who": {"type": "string"}}}}]


async def save(app, body="Do the thing", script="read -r args; echo \"got $args\"", test="true", **kw):
    return await app.skills.save("hello-tool", "Greets people when asked", body, {"scripts/greet.sh": script, "scripts/test.sh": test}, TOOL, **kw)


async def test_save_makes_a_working_versioned_tool(make_app):
    from castellan.tools.registry import RunContext, ToolSession

    app = await make_app(start=False)
    assert (await save(app))["version"] == 1
    ctx = RunContext(app, app.orchestrator.submit("x"), "general", "general")
    session = ToolSession(ctx, app.registry.select(["skill"]))
    assert 'got {"who": "Ada"}' in (await session.call("hello_tool__greet", {"who": "Ada"})).text
    assert "Do the thing" in app.skills.load("hello-tool") and "hello-tool" in app.skills.catalog()

    await save(app, body="Do it better")
    assert "better" in app.skills.load("hello-tool")
    rolled = await app.skills.rollback("hello-tool", 1)
    assert rolled["version"] == 3 and "Do the thing" in app.skills.load("hello-tool")


@pytest.mark.parametrize("change,message", [({"script": "if then"}, "syntax error"), ({"test": "echo nope; exit 3"}, "nope")])
async def test_broken_updates_leave_the_working_version(make_app, change, message):
    app = await make_app(start=False)
    await save(app)
    with pytest.raises(SkillError, match=message):
        await save(app, body="new", **change)
    assert app.skills.get("hello-tool")["version"] == 1 and "Do the thing" in app.skills.load("hello-tool")


async def test_paths_cannot_escape(make_app):
    app = await make_app(start=False)
    with pytest.raises(SkillError):
        await app.skills.save("evil-skill", "Tries to escape its folder", "x", {"../../x.sh": "true"})
    with pytest.raises(SkillError):
        app.skills.folder("../etc")


async def test_third_party_skills_start_disabled_and_can_update(make_app, tmp_path):
    app = await make_app(start=False)
    source = tmp_path / "ext"
    source.mkdir()
    (source / "SKILL.md").write_text("---\nname: ext-skill\ndescription: An external skill for tests\n---\nVersion one\n")
    (source / "scripts").mkdir()
    (source / "scripts/test.sh").write_text("exit 1\n")  # must not run on install
    assert not (await app.skills.install(str(source)))[0]["enabled"]
    with pytest.raises(SkillError, match="disabled"):
        app.skills.load("ext-skill")
    app.skills.set_enabled("ext-skill", True)
    (source / "SKILL.md").write_text("---\nname: ext-skill\ndescription: An external skill for tests\n---\nVersion two\n")
    assert (await app.skills.update("ext-skill"))[0]["enabled"]
    assert "Version two" in app.skills.load("ext-skill")


async def test_builtin_skills_install_and_keep_the_owners_choice(make_app):
    app = await make_app()
    names = {s["name"] for s in app.skills.listing()}
    assert {"docker-admin", "gitlab-admin", "linux-troubleshooting", "aws-admin", "kubernetes-admin", "software-development", "web-research",
            "home-automation"} <= names
    app.skills.set_enabled("aws-admin", False)
    app.db.update("skills", {"name": "aws-admin"}, source="older-release")
    await app.skills.start()
    row = app.skills.get("aws-admin")
    assert row["version"] == 2 and not row["enabled"]
