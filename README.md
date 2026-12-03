# Second Wind

A pixel art dragon that lives in a corner of your Windows desktop and eats your GitHub commits.

**Why "Second Wind":** after a pause, the dragon gets its fire back. Its flame is its breath, and
coming back to code is your second wind.

## Status

Early development. Nothing is playable yet.

## Documentation

- [Game design](docs/concept.md): what the game does and its design pillars.
- [Architecture decision records](docs/adr/): how it is built and why.

## Run it

Second Wind is a Windows desktop app. You need Python 3.12 or later and
[uv](https://docs.astral.sh/uv/).

```
uv sync
uv run python -m second_wind
```

For now this prints the version and exits.

## Your data

All data is stored locally on your PC. There is no server, account or telemetry.

## License

MIT. See [LICENSE](LICENSE).
