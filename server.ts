import express, { Request, Response } from 'express';
import { spawn } from 'child_process';
import fs from 'fs';
import path from 'path';
import { fileURLToPath } from 'url';
import dotenv from 'dotenv';

dotenv.config();

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);

const PYTHON_BIN = fs.existsSync(path.join(__dirname, '.venv/bin/python'))
  ? path.join(__dirname, '.venv/bin/python')
  : 'python3';

const PIPELINE_SCRIPT = path.join(__dirname, 'run_pipeline.py');

// Serialize DuckDB-backed Python executions to avoid file lock contention.
let pipelineQueue: Promise<unknown> = Promise.resolve();

function runPythonPipeline(
  args: string[],
  extraEnv: Record<string, string> = {}
): Promise<Record<string, unknown>> {
  const task = async () => {
    return new Promise<Record<string, unknown>>((resolve, reject) => {
      const child = spawn(PYTHON_BIN, [PIPELINE_SCRIPT, ...args], {
        cwd: __dirname,
        env: {
          ...process.env,
          ...extraEnv,
        },
        stdio: ['ignore', 'pipe', 'pipe'],
      });

      let stdout = '';
      let stderr = '';

      child.stdout.on('data', (chunk: Buffer) => {
        stdout += chunk.toString('utf-8');
      });

      child.stderr.on('data', (chunk: Buffer) => {
        stderr += chunk.toString('utf-8');
      });

      child.on('error', (err) => {
        reject(new Error(`Failed to start Python pipeline: ${err.message}`));
      });

      child.on('close', (code) => {
        if (code !== 0) {
          try {
            const parsedErr = JSON.parse(stderr.trim());
            reject(new Error(parsedErr.error || stderr.trim() || `Pipeline exited with code ${code}`));
          } catch {
            reject(new Error(stderr.trim() || stdout.trim() || `Pipeline exited with code ${code}`));
          }
          return;
        }
        try {
          const parsed = JSON.parse(stdout.trim());
          resolve(parsed as Record<string, unknown>);
        } catch (err) {
          reject(new Error(`Invalid JSON from Python pipeline: ${(err as Error).message}`));
        }
      });
    });
  };

  const next = pipelineQueue.then(task, task);
  pipelineQueue = next.catch(() => undefined);
  return next;
}

function extractBearerToken(req: Request): string | null {
  const auth = req.headers.authorization;
  if (!auth || !auth.startsWith('Bearer ')) {
    return null;
  }
  const token = auth.slice('Bearer '.length).trim();
  return token || null;
}

async function startServer() {
  const app = express();
  const PORT = Number(process.env.PORT || 3000);

  app.use(express.json({ limit: '1mb' }));

  app.get('/api/health', (_req: Request, res: Response) => {
    res.json({ ok: true, pythonBin: PYTHON_BIN });
  });

  app.get('/api/triage/status', async (req: Request, res: Response) => {
    try {
      const accountId = typeof req.query.accountId === 'string' ? req.query.accountId : '';
      const args = ['status'];
      if (accountId) {
        args.push('--account-id', accountId);
      }
      const data = await runPythonPipeline(args);
      res.json(data);
    } catch (err) {
      res.status(500).json({ error: (err as Error).message });
    }
  });

  app.post('/api/triage/ingest', async (req: Request, res: Response) => {
    try {
      const source = req.body?.source === 'live' ? 'live' : 'sandbox';
      const query = typeof req.body?.query === 'string' ? req.body.query.trim() : '';
      const maxMessages = Number(req.body?.maxMessages || 150);
      const full = Boolean(req.body?.full);

      const extraEnv: Record<string, string> = {};
      if (source === 'live') {
        const token = extractBearerToken(req);
        if (!token) {
          res.status(401).json({ error: 'Gmail sign-in required for live inbox sync.' });
          return;
        }
        extraEnv.GMAIL_ACCESS_TOKEN = token;
      }

      const args = [
        'ingest',
        '--source',
        source,
        '--max-messages',
        String(Math.min(Math.max(maxMessages, 1), 250)),
      ];
      if (query) {
        args.push('--query', query);
      }
      if (full) {
        args.push('--full');
      }

      const data = await runPythonPipeline(args, extraEnv);
      res.json(data);
    } catch (err) {
      res.status(500).json({ error: (err as Error).message });
    }
  });

  app.post('/api/triage/classify', async (req: Request, res: Response) => {
    try {
      const limit = Number(req.body?.limit || 200);
      const force = Boolean(req.body?.force);
      const args = ['classify', '--limit', String(Math.min(Math.max(limit, 1), 500))];
      if (force) {
        args.push('--force');
      }
      const data = await runPythonPipeline(args);
      res.json(data);
    } catch (err) {
      res.status(500).json({ error: (err as Error).message });
    }
  });

  app.post('/api/triage/act', async (req: Request, res: Response) => {
    try {
      const mode = req.body?.mode === 'live' ? 'live' : 'dry_run';
      const source = req.body?.source === 'live' ? 'live' : 'sandbox';
      const limit = Number(req.body?.limit || 200);

      const extraEnv: Record<string, string> = {};
      if (mode === 'live' && source === 'live') {
        const token = extractBearerToken(req);
        if (!token) {
          res.status(401).json({ error: 'Gmail sign-in required for live inbox modifications.' });
          return;
        }
        extraEnv.GMAIL_ACCESS_TOKEN = token;
      }

      const args = [
        'act',
        mode === 'live' ? '--live' : '--dry-run',
        '--source',
        source,
        '--limit',
        String(Math.min(Math.max(limit, 1), 500)),
      ];
      const data = await runPythonPipeline(args, extraEnv);
      res.json(data);
    } catch (err) {
      res.status(500).json({ error: (err as Error).message });
    }
  });

  app.post('/api/triage/evaluate', async (req: Request, res: Response) => {
    try {
      const source = req.body?.source === 'live' ? 'live' : 'sandbox';
      const extraEnv: Record<string, string> = {};
      if (source === 'live') {
        const token = extractBearerToken(req);
        if (!token) {
          res.status(401).json({ error: 'Gmail sign-in required to evaluate live label state.' });
          return;
        }
        extraEnv.GMAIL_ACCESS_TOKEN = token;
      }
      const data = await runPythonPipeline(['evaluate', '--source', source], extraEnv);
      res.json(data);
    } catch (err) {
      res.status(500).json({ error: (err as Error).message });
    }
  });

  app.post('/api/triage/override', async (req: Request, res: Response) => {
    try {
      const messageId = typeof req.body?.messageId === 'string' ? req.body.messageId.trim() : '';
      const labels = Array.isArray(req.body?.labels)
        ? req.body.labels.map((l: unknown) => String(l).trim()).filter(Boolean)
        : [];
      const source = req.body?.source === 'live' ? 'live' : 'sandbox';

      if (!messageId || labels.length === 0) {
        res.status(400).json({ error: 'messageId and non-empty labels array are required.' });
        return;
      }

      const extraEnv: Record<string, string> = {};
      if (source === 'live') {
        const token = extractBearerToken(req);
        if (!token) {
          res.status(401).json({ error: 'Gmail sign-in required to apply live label overrides.' });
          return;
        }
        extraEnv.GMAIL_ACCESS_TOKEN = token;
      }

      const data = await runPythonPipeline(
        [
          'override',
          '--message-id',
          messageId,
          '--labels',
          labels.join(','),
          '--source',
          source,
        ],
        extraEnv
      );
      res.json(data);
    } catch (err) {
      res.status(500).json({ error: (err as Error).message });
    }
  });

  app.post('/api/triage/reset', async (req: Request, res: Response) => {
    try {
      const accountId =
        typeof req.body?.accountId === 'string' && req.body.accountId.trim()
          ? req.body.accountId.trim()
          : 'sandbox-inbox@acme-corp.example';
      const data = await runPythonPipeline(['reset', '--account-id', accountId]);
      res.json(data);
    } catch (err) {
      res.status(500).json({ error: (err as Error).message });
    }
  });

  if (process.env.NODE_ENV !== 'production') {
    const { createServer: createViteServer } = await import('vite');
    const vite = await createViteServer({
      server: { middlewareMode: true },
      appType: 'spa',
    });
    app.use(vite.middlewares);
  } else {
    const distDir = path.join(__dirname, 'dist');
    app.use(express.static(distDir));
    app.get('/{*splat}', (_req: Request, res: Response) => {
      res.sendFile(path.join(distDir, 'index.html'));
    });
  }

  app.listen(PORT, '0.0.0.0', () => {
    console.log(`Server listening on http://0.0.0.0:${PORT}`);
  });
}

startServer().catch((err) => {
  console.error('Server startup error:', err);
  process.exit(1);
});
