// Custom resource: the CloudFront key pair for the photo URLs. The private key is stored in the secret under stage
// r<Rotation> and never returned or logged; the handler returns the public key. An existing rotation returns its key;
// a lower rotation is refused except during a rollback, so a forgotten -c photoKeyRotation can't restore a revoked key.
import { generateKeyPairSync, createPublicKey } from 'node:crypto';
import {
  SecretsManagerClient, DescribeSecretCommand, GetSecretValueCommand, PutSecretValueCommand,
  UpdateSecretVersionStageCommand,
} from '@aws-sdk/client-secrets-manager';
import { CloudFormationClient, DescribeStacksCommand } from '@aws-sdk/client-cloudformation';

const secrets = new SecretsManagerClient({});
const cloudformation = new CloudFormationClient({});

// The stored keys' rotations, from their version stages r<n>: [{ rotation, versionId }].
async function storedRotations(secretArn) {
  const { VersionIdsToStages: versions = {} } = await secrets.send(new DescribeSecretCommand({ SecretId: secretArn }));
  return Object.entries(versions).flatMap(([versionId, stages]) => stages
    .map((stage) => /^r([0-9]+)$/.exec(stage)).filter(Boolean).map((match) => ({ rotation: Number(match[1]), versionId })));
}

// A secret holds at most 20 staging labels, so only the new rotation and the previous one (for a rollback) keep theirs.
async function dropOldLabels(secretArn, keep) {
  for (const { rotation: old, versionId } of await storedRotations(secretArn)) {
    if (!keep.includes(old)) {
      await secrets.send(new UpdateSecretVersionStageCommand({
        SecretId: secretArn, VersionStage: `r${old}`, RemoveFromVersionId: versionId,
      }));
    }
  }
}

async function rollingBack(stackId) {
  const { Stacks: [stack] = [] } = await cloudformation.send(new DescribeStacksCommand({ StackName: stackId }));
  return /ROLLBACK_IN_PROGRESS$/.test(stack?.StackStatus ?? '');
}

async function storedKey(secretArn, stage) {
  try {
    return (await secrets.send(new GetSecretValueCommand({ SecretId: secretArn, VersionStage: stage }))).SecretString;
  } catch (error) {
    if (error.name === 'ResourceNotFoundException') return null; // no key for this rotation yet
    throw error;
  }
}

export const handler = async (event) => {
  const { SecretArn: secretArn, Rotation: rotation } = event.ResourceProperties;
  const physicalId = `photo-signing-key-${rotation}`;
  if (event.RequestType === 'Delete') return { PhysicalResourceId: event.PhysicalResourceId };
  if (!/^[1-9][0-9]{0,3}$/.test(String(rotation))) throw new Error(`invalid Rotation ${rotation}: 1 to 9999, no leading zeros`);

  // A new, empty secret at the same rotation would get a new key under the same name; a higher rotation is fine.
  const replacedSecret = event.RequestType === 'Update' && event.OldResourceProperties?.SecretArn
    && event.OldResourceProperties.SecretArn !== secretArn
    && Number(rotation) <= Number(event.OldResourceProperties.Rotation);
  const highest = Math.max(0, ...(await storedRotations(secretArn)).map((stored) => stored.rotation));
  if (replacedSecret && !(await rollingBack(event.StackId))) {
    // CloudFront can't change a public key in place.
    throw new Error('The photo signing secret was replaced. Deploy the Web stack with the next '
      + `-c photoKeyRotation (higher than ${event.OldResourceProperties.Rotation}) to make a new key pair.`);
  }
  if (Number(rotation) < highest && !(await rollingBack(event.StackId))) {
    throw new Error(`photoKeyRotation ${rotation} is lower than the current rotation ${highest}: going back would trust `
      + `a key that a rotation replaced. Deploy the Web stack with -c photoKeyRotation=${highest} (or higher).`);
  }
  const stage = `r${rotation}`;
  const existing = await storedKey(secretArn, stage);
  if (existing) {
    const publicPem = createPublicKey(existing).export({ type: 'spki', format: 'pem' });
    return { PhysicalResourceId: physicalId, Data: { PublicKey: publicPem } };
  }
  const { publicKey, privateKey } = generateKeyPairSync('rsa', {
    modulusLength: 2048,
    publicKeyEncoding: { type: 'spki', format: 'pem' },
    privateKeyEncoding: { type: 'pkcs8', format: 'pem' },
  });
  await secrets.send(new PutSecretValueCommand({
    SecretId: secretArn, SecretString: privateKey, VersionStages: ['AWSCURRENT', stage],
  }));
  await dropOldLabels(secretArn, [Number(rotation), highest]);
  return { PhysicalResourceId: physicalId, Data: { PublicKey: publicKey } };
};
