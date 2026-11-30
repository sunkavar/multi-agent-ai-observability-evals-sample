import { BedrockModel } from '@strands-agents/sdk/models/bedrock';
import { getModelConfig } from '../prompt-loader.js';

const DEFAULT_MODEL_ID = 'global.anthropic.claude-haiku-5-5';

/** The Bedrock model from prompts.json, else MODEL_ID, with the same fallback as the Python agents. */
export function loadModel(): BedrockModel {
  const managed = getModelConfig('recommender_system');
  const modelId = managed?.modelId ?? process.env.MODEL_ID ?? DEFAULT_MODEL_ID;
  // Haiku 5.5 thinks by default; ranking a few places doesn't need it.
  return new BedrockModel({
    modelId,
    maxTokens: 1024,
    ...(managed?.parameters ?? {}),
    additionalRequestFields: { thinking: { type: 'disabled' } },
  });
}
