# ---------------------------------------------------------------- IAM for tasks
data "aws_iam_policy_document" "ecs_assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["ecs-tasks.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "execution" {
  name               = "${local.name}-task-execution"
  assume_role_policy = data.aws_iam_policy_document.ecs_assume.json
}

resource "aws_iam_role_policy_attachment" "execution" {
  role       = aws_iam_role.execution.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AmazonECSTaskExecutionRolePolicy"
}

resource "aws_iam_role_policy" "read_secrets" {
  name   = "read-app-secrets"
  role   = aws_iam_role.execution.id
  policy = jsonencode({
    Version   = "2012-10-17"
    Statement = [{
      Effect   = "Allow"
      Action   = ["secretsmanager:GetSecretValue"]
      Resource = [aws_secretsmanager_secret.app.arn, aws_db_instance.postgres.master_user_secret[0].secret_arn]
    }]
  })
}

resource "aws_iam_role" "task" {
  name               = "${local.name}-task"
  assume_role_policy = data.aws_iam_policy_document.ecs_assume.json
}

# ---------------------------------------------------------------- cluster + logs
resource "aws_ecs_cluster" "this" {
  name = local.name
  setting {
    name  = "containerInsights"
    value = "enabled"
  }
}

resource "aws_cloudwatch_log_group" "app" {
  for_each          = toset(["api", "worker", "web"])
  name              = "/ecs/${local.name}/${each.key}"
  retention_in_days = 30
}

locals {
  registry   = split("/", aws_ecr_repository.repo["shippilot-api"].repository_url)[0]
  app_secret = aws_secretsmanager_secret.app.arn
  db_secret  = aws_db_instance.postgres.master_user_secret[0].secret_arn

  backend_env = [
    { name = "SHIPPILOT_ENV", value = "prod" },
    { name = "SHIPPILOT_DATABASE_URL", value = "postgresql+psycopg://shippilot:{password}@${aws_db_instance.postgres.address}:5432/shippilot" },
    { name = "SHIPPILOT_VECTOR_STORE", value = "pgvector" },
    { name = "SHIPPILOT_QUEUE_BACKEND", value = "redis" },
    { name = "SHIPPILOT_REDIS_URL", value = "rediss://${aws_elasticache_replication_group.redis.primary_endpoint_address}:6379/0" },
    { name = "SHIPPILOT_LLM_PROVIDER", value = var.llm_provider },
    { name = "SHIPPILOT_INTEGRATIONS_BACKEND", value = "github" },
    { name = "SHIPPILOT_GITHUB_REPO", value = var.github_repo },
  ]
  backend_secrets = [
    { name = "SHIPPILOT_DB_PASSWORD", valueFrom = "${local.db_secret}:password::" },
    { name = "SHIPPILOT_JWT_SECRET", valueFrom = "${local.app_secret}:jwt_secret::" },
    { name = "SHIPPILOT_GITHUB_WEBHOOK_SECRET", valueFrom = "${local.app_secret}:github_webhook_secret::" },
    { name = "SHIPPILOT_GITHUB_TOKEN", valueFrom = "${local.app_secret}:github_token::" },
    { name = "SHIPPILOT_ANTHROPIC_API_KEY", valueFrom = "${local.app_secret}:anthropic_api_key::" },
  ]

  services = {
    api = {
      image   = "${local.registry}/shippilot-api:${var.image_tag}"
      cpu     = 512
      memory  = 1024
      port    = 8000
      command = null
      desired = 2
      env     = local.backend_env
      secrets = local.backend_secrets
    }
    worker = {
      image   = "${local.registry}/shippilot-api:${var.image_tag}"
      cpu     = 512
      memory  = 1024
      port    = null
      command = ["python", "-m", "app.ingestion.worker"]
      desired = 1
      env     = local.backend_env
      secrets = local.backend_secrets
    }
    web = {
      image   = "${local.registry}/shippilot-web:${var.image_tag}"
      cpu     = 256
      memory  = 512
      port    = 80
      command = null
      desired = 2
      env     = []
      secrets = []
    }
  }
}

resource "aws_ecs_task_definition" "svc" {
  for_each                 = local.services
  family                   = "${local.name}-${each.key}"
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = each.value.cpu
  memory                   = each.value.memory
  execution_role_arn       = aws_iam_role.execution.arn
  task_role_arn            = aws_iam_role.task.arn
  runtime_platform {
    cpu_architecture        = "X86_64"
    operating_system_family = "LINUX"
  }
  container_definitions = jsonencode([{
    name             = each.key
    image            = each.value.image
    essential        = true
    command          = each.value.command
    environment      = each.value.env
    secrets          = each.value.secrets
    portMappings     = each.value.port == null ? [] : [{ containerPort = each.value.port, protocol = "tcp" }]
    logConfiguration = {
      logDriver = "awslogs"
      options   = {
        awslogs-group         = aws_cloudwatch_log_group.app[each.key].name
        awslogs-region        = var.region
        awslogs-stream-prefix = each.key
      }
    }
  }])
}

resource "aws_ecs_service" "svc" {
  for_each               = local.services
  name                   = "${local.name}-${each.key}"
  cluster                = aws_ecs_cluster.this.id
  task_definition        = aws_ecs_task_definition.svc[each.key].arn
  desired_count          = each.value.desired
  launch_type            = "FARGATE"
  enable_execute_command = true

  deployment_circuit_breaker {
    enable   = true
    rollback = true # a deploy that fails health checks rolls back automatically
  }

  network_configuration {
    subnets         = module.vpc.private_subnets
    security_groups = [aws_security_group.app.id]
  }

  dynamic "load_balancer" {
    for_each = each.value.port == null ? [] : [each.key]
    content {
      target_group_arn = aws_lb_target_group.svc[each.key].arn
      container_name   = each.key
      container_port   = each.value.port
    }
  }

  depends_on = [aws_lb_listener.http]
}

resource "aws_appautoscaling_target" "api" {
  service_namespace  = "ecs"
  resource_id        = "service/${aws_ecs_cluster.this.name}/${aws_ecs_service.svc["api"].name}"
  scalable_dimension = "ecs:service:DesiredCount"
  min_capacity       = 2
  max_capacity       = 6
}

resource "aws_appautoscaling_policy" "api_cpu" {
  name               = "api-cpu-60"
  policy_type        = "TargetTrackingScaling"
  service_namespace  = aws_appautoscaling_target.api.service_namespace
  resource_id        = aws_appautoscaling_target.api.resource_id
  scalable_dimension = aws_appautoscaling_target.api.scalable_dimension
  target_tracking_scaling_policy_configuration {
    target_value = 60
    predefined_metric_specification {
      predefined_metric_type = "ECSServiceAverageCPUUtilization"
    }
  }
}

# ---------------------------------------------------------------- load balancer
resource "aws_lb" "this" {
  name               = local.name
  load_balancer_type = "application"
  subnets            = module.vpc.public_subnets
  security_groups    = [aws_security_group.alb.id]
}

resource "aws_lb_target_group" "svc" {
  for_each    = { api = 8000, web = 80 }
  name        = "${local.name}-${each.key}"
  port        = each.value
  protocol    = "HTTP"
  target_type = "ip"
  vpc_id      = module.vpc.vpc_id
  health_check {
    path    = each.key == "api" ? "/readyz" : "/"
    matcher = "200"
  }
}

resource "aws_lb_listener" "http" {
  load_balancer_arn = aws_lb.this.arn
  port              = 80
  protocol          = "HTTP"
  default_action {
    type             = "forward"
    target_group_arn = aws_lb_target_group.svc["web"].arn
  }
}

resource "aws_lb_listener_rule" "api" {
  listener_arn = aws_lb_listener.http.arn
  priority     = 10
  action {
    type             = "forward"
    target_group_arn = aws_lb_target_group.svc["api"].arn
  }
  condition {
    path_pattern { values = ["/api/*", "/healthz", "/readyz"] }
  }
}
