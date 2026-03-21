## Setup Instructions
The app is run using terraform_apply on GitHub Actions. In order for the repo to be properly cloned on the frontend EC2
server, a secret Personal Access token must be configured for the environment in which the action is to be run. To
configure a personal access token, visit https://github.com/settings/tokens and configure a Personal Access Token
(classic) with repo access. This token should then be added as to a secret called GH_TOKEN at https://github.com/614-group-2/summarizeme/settings/environments.

