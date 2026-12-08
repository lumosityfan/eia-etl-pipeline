output "extract_lambda_function_name" {
  value = module.extract_lambda_function.lambda_function_name
}

output "extract_lambda_function_arn" {
  value = module.extract_lambda_function.lambda_function_arn
}

output "transform_lambda_function_name" {
  value = module.transform_lambda_function.lambda_function_name
}

output "transform_lambda_function_arn" {
  value = module.transform_lambda_function.lambda_function_arn
}

output "load_lambda_function_name" {
  value = module.load_lambda_function.lambda_function_name
}

output "load_lambda_function_arn" {
  value = module.load_lambda_function.lambda_function_arn
}
