output "url" {
  value = "http://${aws_lb.this.dns_name}"
}

output "ecr_repositories" {
  value = { for k, r in aws_ecr_repository.repo : k => r.repository_url }
}

output "github_deploy_role_arn" {
  description = "Set as the AWS_DEPLOY_ROLE_ARN repository variable in GitHub."
  value       = aws_iam_role.github_deploy.arn
}

output "app_secret_arn" {
  description = "Fill in github_token, github_webhook_secret and anthropic_api_key here."
  value       = aws_secretsmanager_secret.app.arn
}
