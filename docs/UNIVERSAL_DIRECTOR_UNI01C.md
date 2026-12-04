undefined
## Legacy credential isolation

Generic `OPENAI_API_KEY` and `ARK_API_KEY` are no longer implicit TokenFree credentials. Their default endpoints are the respective providers' own API roots. TokenFree uses its own optional `TOKENFREE_API_KEY` or the encrypted TokenFree channel key. Migration from legacy OPENAI/ARK variables occurs only when the corresponding legacy Base URL explicitly points at `tokenfree.com`. TokenFree's legacy media overlay fills the Ark slot only when no independent Ark key is configured, and never rewrites OpenAI text credentials.
