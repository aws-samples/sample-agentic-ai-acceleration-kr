terraform {
  required_version = ">= 1.6.0"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.75"
    }
    # AgentCore Gateway has no `aws` resource; awscc covers it (its targets do not).
    awscc = {
      source  = "hashicorp/awscc"
      version = "~> 1.112"
    }
    archive = {
      source  = "hashicorp/archive"
      version = "~> 2.8"
    }
  }
}

provider "aws" {
  region = var.region
  default_tags {
    tags = {
      Project    = var.project
      Platform   = var.project
      ManagedBy  = "terraform"
      CostCenter = var.cost_center
    }
  }
}

# CloudFront's certificates live in us-east-1 whatever the stack's region
# (modules/app_hosting). Unused unless app hosting issues its own certificate.
provider "aws" {
  alias  = "us_east_1"
  region = "us-east-1"
  default_tags {
    tags = {
      Project    = var.project
      Platform   = var.project
      ManagedBy  = "terraform"
      CostCenter = var.cost_center
    }
  }
}

provider "awscc" {
  region = var.region
}
