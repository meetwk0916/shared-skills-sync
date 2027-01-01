"""Common subprocess environment for the isolated CLI suites."""
import os


def isolated_env(home):
    env = {key: value for key, value in os.environ.items()
           if not key.startswith(("SKILLS_", "GH_", "GITHUB_", "GIT_"))}
    env.update(HOME=str(home), USERPROFILE=str(home), PYTHONDONTWRITEBYTECODE="1")
    return env
