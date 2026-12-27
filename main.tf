terraform {
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.0"
    }
  }

  backend "s3" {
    key          = "shop/terraform.tfstate"
    region       = "eu-north-1"
    use_lockfile = true
  }
}

# Everything this project builds gets these labels automatically
provider "aws" {
  region = "eu-north-1"
  default_tags {
    tags = { Team = "shop", Project = "resilient-shop" }
  }
}
