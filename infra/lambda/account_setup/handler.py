"""Network stack custom resources.

availability_zones: this account's names for AgentCore's supported AZ IDs; the first `Count` sorted, so stable.
transaction_search: the aws/spans resource policy and the CloudWatchLogs trace destination, each skipped if already in
  place; Delete leaves both, since other workloads may use them.
"""

import json

import boto3

POLICY_NAME = "TransactionSearchAccess"


def availability_zones(event, _context):
    if event["RequestType"] == "Delete":
        return {"PhysicalResourceId": event["PhysicalResourceId"]}
    props = event["ResourceProperties"]
    zone_ids, count = props["ZoneIds"], int(props["Count"])
    zones = boto3.client("ec2").describe_availability_zones(
        AllAvailabilityZones=True,
        Filters=[{"Name": "zone-id", "Values": zone_ids}, {"Name": "state", "Values": ["available"]}],
    )["AvailabilityZones"]
    names = sorted(z["ZoneName"] for z in zones)[:count]
    if len(names) < count:
        raise RuntimeError(f"only {len(names)} of the AgentCore AZ IDs {zone_ids} are available here; need {count}")
    print(f"AgentCore AZ IDs {zone_ids} -> {names}")
    return {
        "PhysicalResourceId": ",".join(names),
        "Data": {f"Zone{i + 1}": name for i, name in enumerate(names)},
    }


def _spans_policy_exists(logs, region, account):
    spans = f"arn:aws:logs:{region}:{account}:log-group:aws/spans"
    for policy in logs.describe_resource_policies(limit=50).get("resourcePolicies", []):
        document = policy.get("policyDocument", "")
        if "xray.amazonaws.com" in document and spans in document:
            return True
    return False


def transaction_search(event, _context):
    if event["RequestType"] == "Delete":
        return {"PhysicalResourceId": event["PhysicalResourceId"]}
    region, account = event["ResourceProperties"]["Region"], event["ResourceProperties"]["Account"]
    logs = boto3.client("logs")
    if _spans_policy_exists(logs, region, account):
        print("A resource policy already lets X-Ray write to aws/spans; keeping it")
    else:
        logs.put_resource_policy(policyName=POLICY_NAME, policyDocument=json.dumps({
            "Version": "2012-10-17",
            "Statement": [{
                "Sid": "TransactionSearchXRayAccess",
                "Effect": "Allow",
                "Principal": {"Service": "xray.amazonaws.com"},
                "Action": "logs:PutLogEvents",
                "Resource": [
                    f"arn:aws:logs:{region}:{account}:log-group:aws/spans:*",
                    f"arn:aws:logs:{region}:{account}:log-group:/aws/application-signals/data:*",
                ],
                "Condition": {
                    "ArnLike": {"aws:SourceArn": f"arn:aws:xray:{region}:{account}:*"},
                    "StringEquals": {"aws:SourceAccount": account},
                },
            }],
        }))
        print(f"Created the resource policy {POLICY_NAME}")
    xray = boto3.client("xray")
    if xray.get_trace_segment_destination().get("Destination") == "CloudWatchLogs":
        print("The trace segment destination is already CloudWatchLogs")
    else:
        xray.update_trace_segment_destination(Destination="CloudWatchLogs")
        print("Set the trace segment destination to CloudWatchLogs")
    return {"PhysicalResourceId": f"transaction-search-{account}-{region}"}
