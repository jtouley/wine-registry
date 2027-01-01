"""Where the Space stands: its stage, the names of its secrets and whether it is protected. Only reads."""

from huggingface_hub import HfApi

a = HfApi()
space = a.whoami()["name"] + "/wine-registry-online"
r = a.get_space_runtime(space)
print(
    r.stage,
    r.hardware,
    {k: v for k, v in (r.raw or {}).items() if k in ("errorMessage", "replicas", "sha", "domains")},
)
print("secrets:", sorted(a.get_space_secrets(space)) if hasattr(a, "get_space_secrets") else "n/a")
i = a.space_info(space)
print("private/protected:", i.private, getattr(i, "visibility", None), i.sha[:8])
