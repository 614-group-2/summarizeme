# [SummarizeMe](https://github.com/614-group-2/summarizeme) Automated Lecture Summarization Tool

### Introduction
SummarizeMe is an AWS-powered lecture summarization tool which uses AI services to transcribe lecture recordings,
extract key topics, generate summaries, and present audio output to users. The application runs fully on the cloud,
making use of many services provided by AWS, including Transcribe, Comprehend, Bedrock, Polly, EC2, S3, DynamoDB,
Lambda, API Gateway, and CloudWatch, all provisioned using Terraform scripts for consistency and repeatability. Below is
a brief User Guide for SummarizeMe, including how to correctly configure the needed GitHub Environment secrets, how to
run and access the application through GitHub Actions, and a brief description of some of the features of the app. 

## User Guide
The following user guide presents all the needed information for spinning up the application, all the way from initial
setup to summarizing your first lecture. Where appropriate, images are included to provide clarity.

### Initial Setup
In order to run correctly, SummarizeMe needs access to a handful of important, secret values, including AWS credentials
and a GitHub Personal Access Token. To begin configuring your personal environment for the repo, navigate to the 
[environment settings](https://github.com/614-group-2/summarizeme/settings/environments) page of the SummarizeMe GitHub repository.

Note: for course instructors, environments have already been created with placeholder values for each of the required 
secrets. Please replace these values with the correct ones, as described in the following section. 

Once there, create a new environment, named for your GitHub username, and add each of the following secrets: 
- `ALERT_EMAIL`: The email address to which you'd like any CloudWatch SNS alerts to be sent for this run of the app
- `AWS_ACCESS_KEY_ID`: The ID of an AWS Secret Access Key, which can be created [here](https://us-east-1.console.aws.amazon.com/iam/home?region=us-east-1#/security_credentials/access-key-wizard)
- `AWS_SECRET_ACCESS_KEY`: The actual Secret Access Key value, obtained by downloading the csv for a created access key
- `GH_TOKEN`: A GitHub Personal Access Token (classic), which can be created [here](https://github.com/settings/tokens)
  - This allows the SummarizeMe repository to be properly cloned onto the EC2 server that serves the frontend
- `TF_STATE_KEY`: The path/name of the terraform state file. Should be of the form `state/{Environment Name}/terraform.tfstate`
- `TF_VAR_EC2_KEY_NAME`: AWS Key Pair name to be used for the frontend EC2 instance. 

Once all secrets are correctly added, the environment page should look like the following image:
![Screenshot of completed secrets list](./user_guide/readme_images/completed_env.png)

If so, initial setup is complete!

### Running the Application
The application is run using a GitHub Actions Workflow. To run the application, navigate to the [Actions tab](https://github.com/614-group-2/summarizeme/actions/workflows/main.yml)
for the main workflow. Open the "Run workflow" menu, and select the `main` branch, your environment, and
the "terraform_apply" Terraform Action. Example:
![Example image for workflow run](./user_guide/readme_images/run_workflow_apply.png)

Click "Run workflow" at the bottom of the menu to start the Terraform Apply process. You should be taken to a screen
showing the progress of the run, which should take about 2 minutes to complete. Once it has finished, click into the
finished workflow run and open the output for the "Terraform Apply" step, as shown in the following screenshots. 
![Workflow in progress](./user_guide/readme_images/workflow_running.png)
![Workflow Finished](./user_guide/readme_images/workflow_done.png)
![TF Apply Dropdown](./user_guide/readme_images/dropdown.png)


At the bottom of the output for Terraform Apply, the public IP address of the frontend EC2 server will be displayed,
along with some other values that are useful for debugging:

> **Note:** After the workflow completes, the application may take a few additional minutes to become accessible as the EC2 instance finishes its startup process. If you see a connection error when
first navigating to the EC2 IP, wait 2-3 minutes and try again.

![EC2 IP](./user_guide/readme_images/ec2_ip.png)

In a new browser tab, navigate to `http://{ec2_public_ip}`, using the IP from the Terraform output. You should see the
SummarizeMe login page!

> **Note:** It is important to use `http` rather than `https` in the url, as SummarizeMe is not yet configured to support `https` traffic 

![Login Page](./user_guide/readme_images/login_page.png)

### Using the App
You are now fully able to use and interact with our application! Some things you should try include:
- Creating and logging into an account.
  - Use our sign up page, then sign in via our login page. Credentials are securely managed via AWS Cognito, and all user data is protected behind account authentication.
- Uploading a lecture.
  - We've included some example recordings in a Google Drive folder, which can be found [here](https://drive.google.com/drive/u/1/folders/1gzWz6FvmJnZ4lJ52ui-Utb74MlJpCL3j) and can be
  accessed by anyone with an RIT email address. Give one a try!
- Viewing your lecture summary and key topics.
  - Once a lecture is processed, clicking on the arrow on its dashboard entry will show the results page, where you can
    browse the transcript, view the AI-Generated summaries of both the full lecture and individual key topics, and
  listen to a Text-to-Speech reading of the main summary

#### Application Screenshots
Below are some images demonstrating the core interaction workflow for our application.

**Signup Page** — Create a new account to get started.
![Signup Page](./user_guide/readme_images/signup.jpg)

**Upload Page** — Enter a lecture title, select an audio or video file, and choose your summary options before starting the processing pipeline.
![Upload Page](./user_guide/readme_images/upload.jpg)

**Dashboard** — View all submitted lectures and their current processing status. Click the arrow on a completed job to view results.
![Dashboard](./user_guide/readme_images/dashboard.jpg)

**Results Page** — Browse AI-generated summaries by topic and listen to the text-to-speech audio summary via Polly.
![Results Page](./user_guide/readme_images/resultspage.jpg)

**Results Page - Transcript** — View the full transcript of the lecture.
![Results Transcript](./user_guide/readme_images/resultstranscript.jpg)

### Observability & Alerting
SummarizeMe monitors pipeline health using a custom CloudWatch metric called `WorkflowErrorCount` in the `SummarizeMe/Workflows` namespace. This metric is incremented 
any time a workflow failure is detected across the AI pipeline.

- **Metric:** `WorkflowErrorCount` (namespace: `SummarizeMe/Workflows`)
- **Alarm name:** `summarizeme-workflow-failure`
- **Threshold:** Triggers when count is greater than 0 within a 60-second period — meaning any single failure fires the alarm
- **SNS topic:** `summarizeme-alerts` — sends an email notification to the address configured in `ALERT_EMAIL`

**To trigger during testing:** Create a plain text file, write any content in it, then rename it with a `.mp4` extension. 
We've included one such file, called `bad.mp4`, along with our sample lectures [here](https://drive.google.com/drive/u/1/folders/1gzWz6FvmJnZ4lJ52ui-Utb74MlJpCL3j).
Upload it through the app as a lecture recording. It will pass the file type check but Transcribe will fail to process 
it, logging `"AWS error while starting transcription"` which increments the `WorkflowErrorCount` metric. The alarm will fire 
within 60 seconds and an email notification will be sent to the address configured in `ALERT_EMAIL`. Both failure and recovery notifications are supported.

### Tearing Down the App
When finished using the app, be sure to tear down all resources to prevent unwanted AWS charges. To do this, simply
re-run the GitHub Actions Workflow using the same branch and environment, but with "terraform_destroy" selected as the
Terraform Action to Perform. 

### Cost Awareness
AWS Transcribe is the most significant per-use cost at $0.024 per audio minute — approximately $14.40/month at 600 minutes of audio. All other services including Lambda, 
S3, DynamoDB, Cognito, and CloudWatch remain within or near the AWS free tier at typical usage levels. Always run terraform destroy when finished to avoid ongoing EC2 charges.

### Additional Documentation:
This was useful for us to keep track of during development, so we've decided to leave it here for posterity

#### S3 Bucket Prefixes
SummarizeMe makes use of a backend S3 bucket to store large, unstructured files including lecture recordings, generated
summaries, and outputted Text-to-Speech audio files. To keep these artifacts organized, the following S3 prefix
structure is used, akin to directory organization on a file system. 

 - Uploaded Lectures: `s3://<bucket-name>/uploads/<job-id>/<file-name>`
 - Lecture Transcripts: `s3://<bucket-name>/transcripts/<user-id>__<job-id>.json`
 - AI-Generated Summaries: `s3://<bucket-name>/summaries/<job-id>/<topic-key>-summary.txt`
 - Outputted TTS Files: `s3://<bucket-name>/tts/<job-id>/<topic-key>.mp3`
