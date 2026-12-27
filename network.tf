locals {
  # Two separate data centre zones, so the shop survives losing one
  zones = {
    a = { zone = "eu-north-1a", public = "10.50.1.0/24", database = "10.50.11.0/24" }
    b = { zone = "eu-north-1b", public = "10.50.2.0/24", database = "10.50.12.0/24" }
  }
}

# The shop's own network
resource "aws_vpc" "shop" {
  cidr_block           = "10.50.0.0/16"
  enable_dns_support   = true
  enable_dns_hostnames = true
  tags                 = { Name = "shop-vpc" }
}

# The way in and out to the internet
resource "aws_internet_gateway" "shop" {
  vpc_id = aws_vpc.shop.id
  tags   = { Name = "shop-internet" }
}

# Public sections: for the load balancer and the shop servers
resource "aws_subnet" "public" {
  for_each          = local.zones
  vpc_id            = aws_vpc.shop.id
  cidr_block        = each.value.public
  availability_zone = each.value.zone
  tags              = { Name = "shop-public-${each.key}" }
}

resource "aws_route_table" "public" {
  vpc_id = aws_vpc.shop.id
  tags   = { Name = "shop-public" }

  route {
    cidr_block = "0.0.0.0/0"
    gateway_id = aws_internet_gateway.shop.id
  }
}

resource "aws_route_table_association" "public" {
  for_each       = aws_subnet.public
  subnet_id      = each.value.id
  route_table_id = aws_route_table.public.id
}

# Database sections: no route to the internet
resource "aws_subnet" "database" {
  for_each          = local.zones
  vpc_id            = aws_vpc.shop.id
  cidr_block        = each.value.database
  availability_zone = each.value.zone
  tags              = { Name = "shop-database-${each.key}" }
}

# The default firewall has no rules, so it blocks everything
resource "aws_default_security_group" "shop" {
  vpc_id = aws_vpc.shop.id
}

# Record network traffic
resource "aws_cloudwatch_log_group" "flow_logs" {
  #checkov:skip=CKV_AWS_158:Uses default AWS encryption to avoid the cost of a custom key
  name              = "/shop/vpc-flow-logs"
  retention_in_days = 365
}

resource "aws_iam_role" "flow_logs" {
  name = "shop-flow-logs"

  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Action    = "sts:AssumeRole"
      Principal = { Service = "vpc-flow-logs.amazonaws.com" }
    }]
  })
}

resource "aws_iam_role_policy" "flow_logs" {
  name = "write-flow-logs"
  role = aws_iam_role.flow_logs.id

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect = "Allow"
      Action = [
        "logs:CreateLogStream",
        "logs:PutLogEvents",
        "logs:DescribeLogGroups",
        "logs:DescribeLogStreams"
      ]
      Resource = "${aws_cloudwatch_log_group.flow_logs.arn}:*"
    }]
  })
}

resource "aws_flow_log" "shop" {
  vpc_id          = aws_vpc.shop.id
  traffic_type    = "ALL"
  iam_role_arn    = aws_iam_role.flow_logs.arn
  log_destination = aws_cloudwatch_log_group.flow_logs.arn
}
