locals {
  workflow_metric_namespace  = "SummarizeMe/Workflows"
  workflow_error_metric_name = "WorkflowErrorCount"
}

# SNS topic used by CloudWatch alarms to fan out notifications
resource "aws_sns_topic" "app_alerts" {
  name = "summarizeme-alerts"
}

# Email subscriptions are populated from ALERT_EMAIL in actions.
resource "aws_sns_topic_subscription" "email_alert" {
  count     = length(nonsensitive(var.alert_emails))
  topic_arn = aws_sns_topic.app_alerts.arn
  protocol  = "email"
  endpoint  = var.alert_emails[count.index]
}

# Convert process_lecture failure log lines into a shared workflow error metric
resource "aws_cloudwatch_log_metric_filter" "process_transcription_errors" {
  name           = "summarizeme-process-transcription-errors"
  log_group_name = aws_cloudwatch_log_group.lambda_logs.name
  pattern        = "\"AWS error while starting transcription\""

  metric_transformation {
    name      = local.workflow_error_metric_name
    namespace = local.workflow_metric_namespace
    value     = "1"
  }
}

# Catch generic uncaught failures from the process_lecture lambda
resource "aws_cloudwatch_log_metric_filter" "process_unhandled_errors" {
  name           = "summarizeme-process-unhandled-errors"
  log_group_name = aws_cloudwatch_log_group.lambda_logs.name
  pattern        = "\"Unhandled error\""

  metric_transformation {
    name      = local.workflow_error_metric_name
    namespace = local.workflow_metric_namespace
    value     = "1"
  }
}

# Count completion-handler failures after transcribe is done
resource "aws_cloudwatch_log_metric_filter" "completion_pipeline_failures" {
  name           = "summarizeme-completion-pipeline-failures"
  log_group_name = aws_cloudwatch_log_group.lambda_completion_logs.name
  pattern        = "\"Downstream AI pipeline failed after transcription\""

  metric_transformation {
    name      = local.workflow_error_metric_name
    namespace = local.workflow_metric_namespace
    value     = "1"
  }
}

# Count explicit failed job transitions written by the completion handler
resource "aws_cloudwatch_log_metric_filter" "completion_failed_jobs" {
  name           = "summarizeme-completion-failed-jobs"
  log_group_name = aws_cloudwatch_log_group.lambda_completion_logs.name
  pattern        = "\"Marked job\" \"FAILED\""

  metric_transformation {
    name      = local.workflow_error_metric_name
    namespace = local.workflow_metric_namespace
    value     = "1"
  }
}

# Trigger SNS notifications as soon as any workflow failure metric is recorded
resource "aws_cloudwatch_metric_alarm" "workflow_failure" {
  alarm_name          = "summarizeme-workflow-failure"
  alarm_description   = "Triggers when the SummarizeMe pipeline records a workflow failure."
  comparison_operator = "GreaterThanThreshold"
  evaluation_periods  = 1
  datapoints_to_alarm = 1
  metric_name         = local.workflow_error_metric_name
  namespace           = local.workflow_metric_namespace
  period              = 60
  statistic           = "Sum"
  threshold           = 0
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.app_alerts.arn]
  ok_actions          = [aws_sns_topic.app_alerts.arn]
}

# dashboard for pipeline debugging:failures, lambda, and recent logs
resource "aws_cloudwatch_dashboard" "main" {
  dashboard_name = "SummarizeMe-Health"
  dashboard_body = jsonencode({
    widgets = [
      {
        type   = "metric"
        x      = 0
        y      = 0
        width  = 12
        height = 6
        properties = {
          metrics = [
            [local.workflow_metric_namespace, local.workflow_error_metric_name, { stat = "Sum", label = "Workflow Failures" }]
          ]
          period = 300
          stat   = "Sum"
          region = var.aws_region
          title  = "Workflow Failures"
          view   = "timeSeries"
        }
      },
      {
        type   = "metric"
        x      = 12
        y      = 0
        width  = 12
        height = 6
        properties = {
          metrics = [
            ["AWS/Lambda", "Errors", "FunctionName", aws_lambda_function.process_lecture.function_name, { stat = "Sum", label = "Errors" }],
            [".", "Invocations", ".", ".", { stat = "Sum", label = "Invocations", yAxis = "right" }]
          ]
          period = 300
          region = var.aws_region
          title  = "Process Lecture Lambda Health"
          view   = "timeSeries"
        }
      },
      {
        type   = "metric"
        x      = 0
        y      = 6
        width  = 12
        height = 6
        properties = {
          metrics = [
            ["AWS/Lambda", "Errors", "FunctionName", aws_lambda_function.handle_transcribe_completion.function_name, { stat = "Sum", label = "Errors" }],
            [".", "Invocations", ".", ".", { stat = "Sum", label = "Invocations", yAxis = "right" }]
          ]
          period = 300
          region = var.aws_region
          title  = "Transcribe Completion Lambda Health"
          view   = "timeSeries"
        }
      },
      {
        type   = "metric"
        x      = 12
        y      = 6
        width  = 12
        height = 6
        properties = {
          metrics = [
            ["AWS/Lambda", "Duration", "FunctionName", aws_lambda_function.process_lecture.function_name, { stat = "Average", label = "Process Duration" }],
            ["AWS/Lambda", "Duration", "FunctionName", aws_lambda_function.handle_transcribe_completion.function_name, { stat = "Average", label = "Completion Duration" }]
          ]
          period = 300
          region = var.aws_region
          title  = "Pipeline Lambda Duration"
          view   = "timeSeries"
        }
      },
      {
        type   = "log"
        x      = 0
        y      = 12
        width  = 24
        height = 6
        properties = {
          query = join("\n", [
            "SOURCE '${aws_cloudwatch_log_group.lambda_logs.name}'",
            "| SOURCE '${aws_cloudwatch_log_group.lambda_completion_logs.name}'",
            "| SOURCE '${aws_cloudwatch_log_group.app.name}'",
            "| fields @timestamp, @log, @logStream, @message",
            "| filter @message like /AWS error while starting transcription|Unhandled error|Downstream AI pipeline failed after transcription|FAILED|Error|error/",
            "| sort @timestamp desc",
            "| limit 50",
          ])
          region = var.aws_region
          title  = "Recent Pipeline and App Errors"
          view   = "table"
        }
      }
    ]
  })
}
