"""Recognizes AI libraries and where they sit in the stack.

Two sources: the hand-kept list below, and the official PyPI classifier
"Topic :: Scientific/Engineering :: Artificial Intelligence", declared by whoever publishes.
General-purpose libraries (numpy, pandas, pillow) stay out even though AI projects use them.
To add a missing library, put its name or a * pattern in the right category.
"""
from __future__ import annotations

from fnmatch import fnmatchcase

CLASSIFIER = "Topic :: Scientific/Engineering :: Artificial Intelligence"

CATEGORIES = {
    "llm": "LLMs and agents",
    "model": "Models and training",
    "serve": "Serving and operations",
    "rag": "Vector search and RAG",
    "other": "Other AI",
}

PYPI = {
    "llm": """
        litellm litellm-* openai openai-agents anthropic langchain langchain-* langgraph langgraph-* langserve
        langsmith langfuse langflow langflow-* lfx crewai crewai-* autogen autogen-* autogenstudio ag2 mcp mcp-*
        fastmcp semantic-kernel dspy dspy-ai smolagents pydantic-ai pydantic-ai-* agno phidata guardrails-ai
        nemoguardrails instructor browser-use open-webui google-genai google-generativeai google-adk
        cohere mistralai groq ollama together replicate tiktoken promptflow promptflow-*
        letta mem0ai embedchain guidance outlines outlines-core llm llm-guard garak deepeval ragas marvin
        gpt-researcher metagpt open-interpreter swarms camel-ai a2a-sdk claude-agent-sdk pandasai
        vanna chainlit helicone portkey-ai aisuite strands-agents deepagents""",
    "model": """
        torch torchvision torchaudio torchtext tensorflow tensorflow-* tf-keras keras jax jaxlib flax optax
        transformers diffusers accelerate peft trl bitsandbytes safetensors tokenizers sentence-transformers
        huggingface-hub hf-xet datasets evaluate sentencepiece timm xformers onnx onnxruntime onnxruntime-*
        spacy spacy-* thinc nltk gensim scikit-learn xgboost lightgbm catboost fastai pytorch-lightning lightning
        ultralytics openai-whisper faster-whisper nemo-toolkit paddlepaddle paddleocr easyocr stanza flair
        picklescan modelscan auto-gptq autoawq deepspeed unsloth axolotl llama-cpp-python ctransformers mlx mlx-lm
        torchmetrics lm-eval invokeai comfyui""",
    "serve": """
        vllm sglang lmdeploy bentoml ray mlflow mlflow-* gradio gradio-client wandb clearml aim skypilot kfp kubeflow-*
        sagemaker sagemaker-* comet-ml neptune optuna feast zenml litserve xinference text-generation torchserve
        tensorboard tensorboard-* triton kserve seldon-core dagshub determined label-studio fiftyone""",
    "rag": """
        chromadb chromadb-* qdrant-client pinecone pinecone-client weaviate-client faiss-cpu faiss-gpu pymilvus lancedb
        hnswlib annoy llama-index llama-index-* llama-parse llama-cloud llama-cloud-services haystack-ai farm-haystack
        unstructured unstructured-* docling docling-* fastembed txtai ragflow lightrag-hku graphrag marqo""",
}

NPM = {
    "llm": """
        openai @openai/* @anthropic-ai/* ai @ai-sdk/* langchain @langchain/* langsmith langfuse langfuse-*
        @modelcontextprotocol/* ollama flowise flowise-* @google/generative-ai @google/genai cohere-ai groq-sdk
        @mistralai/* @mastra/* mastra @copilotkit/* tiktoken js-tiktoken gpt-tokenizer promptfoo open-webui
        litellm @dqbd/tiktoken @openrouter/*""",
    "model": """
        @huggingface/* @xenova/transformers @tensorflow/* @tensorflow-models/* onnxruntime-* brain.js""",
    "serve": "mlflow @gradio/client",
    "rag": "chromadb @pinecone-database/* @qdrant/* weaviate-client llamaindex @llamaindex/* vectordb @lancedb/*",
}

MAVEN = {
    "llm": "dev.langchain4j:* org.springframework.ai:* com.openai:* com.anthropic:* io.modelcontextprotocol.sdk:*",
    "model": "ai.djl:* ai.djl.*:* org.tensorflow:* org.deeplearning4j:* com.microsoft.onnxruntime:*",
}

# Carry the AI classifier on PyPI, but are general purpose.
GENERAL = {"numpy", "scipy", "pandas", "dill", "joblib", "numba", "pyarrow", "networkx", "matplotlib", "fsspec",
           "tqdm", "sympy", "pydantic", "polars", "dask", "cloudpickle", "threadpoolctl"}

RULES = {
    "PyPI": {k: v.split() for k, v in PYPI.items()},
    "npm": {k: v.split() for k, v in NPM.items()},
    "Maven": {k: v.split() for k, v in MAVEN.items()},
}


def category(ecosystem: str, name: str, classified: bool = False) -> str | None:
    """Category key, or None if it is not an AI library."""
    for key, patterns in RULES.get(ecosystem, {}).items():
        if any(name == p or ("*" in p and fnmatchcase(name, p)) for p in patterns):
            return key
    return "other" if classified and name not in GENERAL else None
