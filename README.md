# SummarizeMe
SummarizeMe is an AWS-powered lecture summarization tool which uses AI services to transcribe lecture recordings,
extract key topics, generate summaries, and present audio output to users. 

## S3 Bucket Prefixes
SummarizeMe makes use of a backend S3 bucket to store large, unstructured files including lecture recordings, generated
summaries, and outputted Text-to-Speech audio files. To keep these artifacts organized, the following S3 prefix
structure is used, akin to directory organization on a file system. 

 - Uploaded Lectures: s3://<bucket-name>/uploads/<job-id>/<file-name>
 - Lecture Transcripts: s3://<bucket-name>/transcripts/<user-id>__<job-id>.json
 - AI-Generated Summaries: s3://<bucket-name>/summaries/<job-id>/<topic-key>-summary.txt
 - Outputted TTS Files: s3://<bucket-name>/tts/<job-id>/<topic-key>.mp3
