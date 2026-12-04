# provenance-miner (core library)

The dependency-free `provminer` library: sourced-fact extraction with a full
audit trail. This is the package the hosted product (`apps/api`,
`apps/worker`) is built on. It is unchanged by the SaaS build-out.

```sh
pip install -e "packages/core[dev]"
cd packages/core && pytest
```

See the [repository README](../../README.md) for usage and design notes.
