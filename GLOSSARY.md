# Factory terms

- **Delivered build:** a candidate accepted by the build engine. It may still await CI, merge, deployment or operation checks.
- **Release:** a delivered change made available through its intended entry point, with the required behavior and delivery checks observed there.
- **Runtime grant:** an owner's permission for one application's repository to use specified production credentials or read-only data. A generated application cannot grant itself that access.
- **Successful experience:** a prior run with observed downstream delivery checks and their recorded scope. A model's completion claim alone does not qualify.
- **Intervention:** a person or supervising agent changes a running factory request's implementation, inputs or environment outside the factory's normal automatic actions. Initiating a request and preparing its documented environment before the run are setup; rescuing it during the run is intervention.
