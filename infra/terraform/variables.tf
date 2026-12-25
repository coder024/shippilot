variable "region" {
  type    = string
  default = "ap-south-1" # Mumbai, close to Hyderabad
}

variable "environment" {
  type    = string
  default = "demo"
}

variable "image_tag" {
  type        = string
  description = "Git sha of the images to deploy (pushed by the deploy workflow)."
}

variable "github_repo" {
  type        = string
  description = "owner/name of the repository agents work on, and that deploys via OIDC."
  default     = "coder024/shippilot"
}

variable "llm_provider" {
  type    = string
  default = "anthropic"
  validation {
    condition     = contains(["rule_based", "anthropic", "openai"], var.llm_provider)
    error_message = "llm_provider must be rule_based, anthropic or openai."
  }
}

variable "db_instance_class" {
  type    = string
  default = "db.t4g.micro"
}
