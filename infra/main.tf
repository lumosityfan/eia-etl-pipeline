module "storage" {
  source = "./modules/storage"
}

module "compute" {
  source                    = "./modules/compute"
  eia_secret_arn            = module.secrets.secret_arn
  raw_bucket_name           = module.storage.raw_bucket_name
  extract_lambda_role_arn   = module.iam.extract_lambda_role_arn
  processed_bucket_name     = module.storage.processed_bucket_name
  transform_lambda_role_arn = module.iam.transform_lambda_role_arn
  pandas_layer_arn          = var.pandas_layer_arn
  load_lambda_role_arn      = module.iam.load_lambda_role_arn
  db_host                   = module.database.db_host
  db_name                   = module.database.db_name
  sns_topic_arn             = module.messaging.topic_arn
}

module "iam" {
  source               = "./modules/iam"
  eia_secret_arn       = module.secrets.secret_arn
  raw_bucket_arn       = module.storage.raw_bucket_arn
  processed_bucket_arn = module.storage.processed_bucket_arn
  db_resource_id       = module.database.db_resource_id
  sns_topic_arn        = module.messaging.topic_arn
}

module "database" {
  source = "./modules/database"
}

module "secrets" {
  source = "./modules/secrets"
}

module "messaging" {
  source             = "./modules/messaging"
  notification_email = var.notification_email
}

# ---------------------------------------------------------------------------
# EventBridge backup trigger
#
# A fallback path to Airflow's own scheduling: three independent EventBridge
# rules invoke the extract, transform, and load Lambdas directly on a daily
# cron schedule, staggered 15 minutes apart so each stage's upstream data is
# likely to exist by the time the next one fires. No input event is passed --
# all three Lambdas already default to "operate on the latest file from the
# previous stage" when invoked with no event, same as a manual
# `aws lambda invoke` does.
#
# These live here in the root module, not inside the messaging module. The
# compute module already depends on messaging (for sns_topic_arn passed into
# load-lambda); if messaging in turn depended on compute's Lambda ARNs to
# build these rules, that would be a circular module dependency. Keeping
# cross-module glue resources like this at the root avoids it.
#
# Deployed DISABLED by default -- this doubles EIA API calls and SNS
# notifications on any day both Airflow and this fire, which is harmless
# (loads are idempotent) but wasteful and noisy. Flip a rule's `state` to
# "ENABLED" (via the console, or `aws events enable-rule`) only during an
# actual Airflow outage.
# ---------------------------------------------------------------------------

resource "aws_cloudwatch_event_rule" "extract_backup_trigger" {
  name                = "eia-etl-extract-backup-trigger"
  description         = "Backup/fallback trigger for extract-lambda if Airflow is down"
  schedule_expression = "cron(0 6 * * ? *)"
  state               = "DISABLED"
}

resource "aws_cloudwatch_event_target" "extract_backup_trigger" {
  rule = aws_cloudwatch_event_rule.extract_backup_trigger.name
  arn  = module.compute.extract_lambda_function_arn
}

resource "aws_lambda_permission" "allow_eventbridge_extract" {
  statement_id  = "AllowEventBridgeInvokeExtract"
  action        = "lambda:InvokeFunction"
  function_name = module.compute.extract_lambda_function_name
  principal     = "events.amazonaws.com"
  source_arn    = aws_cloudwatch_event_rule.extract_backup_trigger.arn
}

resource "aws_cloudwatch_event_rule" "transform_backup_trigger" {
  name                = "eia-etl-transform-backup-trigger"
  description         = "Backup/fallback trigger for transform-lambda if Airflow is down"
  schedule_expression = "cron(15 6 * * ? *)"
  state               = "DISABLED"
}

resource "aws_cloudwatch_event_target" "transform_backup_trigger" {
  rule = aws_cloudwatch_event_rule.transform_backup_trigger.name
  arn  = module.compute.transform_lambda_function_arn
}

resource "aws_lambda_permission" "allow_eventbridge_transform" {
  statement_id  = "AllowEventBridgeInvokeTransform"
  action        = "lambda:InvokeFunction"
  function_name = module.compute.transform_lambda_function_name
  principal     = "events.amazonaws.com"
  source_arn    = aws_cloudwatch_event_rule.transform_backup_trigger.arn
}

resource "aws_cloudwatch_event_rule" "load_backup_trigger" {
  name                = "eia-etl-load-backup-trigger"
  description         = "Backup/fallback trigger for load-lambda if Airflow is down"
  schedule_expression = "cron(30 6 * * ? *)"
  state               = "DISABLED"
}

resource "aws_cloudwatch_event_target" "load_backup_trigger" {
  rule = aws_cloudwatch_event_rule.load_backup_trigger.name
  arn  = module.compute.load_lambda_function_arn
}

resource "aws_lambda_permission" "allow_eventbridge_load" {
  statement_id  = "AllowEventBridgeInvokeLoad"
  action        = "lambda:InvokeFunction"
  function_name = module.compute.load_lambda_function_name
  principal     = "events.amazonaws.com"
  source_arn    = aws_cloudwatch_event_rule.load_backup_trigger.arn
}
