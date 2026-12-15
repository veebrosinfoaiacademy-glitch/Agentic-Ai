import { useCallback, useEffect, useState } from 'react'

import * as knowledge from '../api/knowledge'
import {
  Alert,
  Badge,
  BulletList,
  Button,
  Card,
  CodeBlock,
  EmptyState,
  ProseBlock,
  Select,
  TextArea,
  TextInput,
} from '../components/common'
import { friendlyError, humanise } from '../utils/errorMessages'

const MODES = [
  { value: 'agent', label: 'Agent chooses (RAG and/or CSL)' },
  { value: 'rag', label: 'RAG only (documents and records)' },
  { value: 'csl', label: 'CSL only (knowledge graph)' },
]

const CREW_MODE = { value: 'crew', label: 'CrewAI agent chooses' }

const PATH_LABELS = {
  rag_documents: 'RAG: documents',
  rag_records: 'RAG: records',
  csl_graph: 'CSL: graph',
}

const EXAMPLES = [
  'Which products did Asha Demo order?',
  'How long do refunds take?',
  'What happens to order O-1002 if it is delayed?',
]

/** One failure, shown with the server's validation list when it sends one. */
function Failure({ error }) {
  if (!error) return null
  return (
    <Alert variant="error" requestId={error.requestId}>
      {friendlyError(error)}
      {error.code === 'ONTOLOGY_INVALID' && <BulletList items={error.details} />}
    </Alert>
  )
}

/** Runs one request at a time and keeps its error. */
function useAction() {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState(null)
  const run = useCallback(async (action) => {
    setBusy(true)
    setError(null)
    try {
      await action()
    } catch (caught) {
      setError(caught)
    } finally {
      setBusy(false)
    }
  }, [])
  return { busy, error, run }
}

function Sources({ sources, onChange }) {
  const { busy, error, run } = useAction()
  const [inspected, setInspected] = useState(null)

  const change = (action) =>
    run(async () => {
      await action()
      setInspected(null)
      await onChange()
    })

  return (
    <Card
      title="1. Sources"
      description="Documents (.txt .md .pdf .docx) and records (.csv .json). Re-uploading a file name replaces it. Loading sample data also replaces both ontologies."
      actions={
        <Button variant="secondary" loading={busy} onClick={() => change(knowledge.loadSamples)}>
          Load sample data
        </Button>
      }
    >
      <div className="space-y-4">
        <label className="block text-sm font-medium text-slate-700">
          Add a file
          <input
            type="file"
            accept=".txt,.md,.pdf,.docx,.csv,.json"
            disabled={busy}
            onChange={(event) => {
              const input = event.target
              const file = input.files?.[0]
              if (file) change(() => knowledge.uploadSource(file)).then(() => (input.value = ''))
            }}
            className="mt-1.5 block w-full text-sm text-slate-600"
          />
        </label>
        <Failure error={error} />
        {sources.length === 0 ? (
          <EmptyState title="No sources yet" description="Load the sample data or add a file." />
        ) : (
          <ul className="divide-y divide-slate-100">
            {sources.map((source) => (
              <li key={source.source_id} className="flex flex-wrap items-center justify-between gap-2 py-2">
                <div className="min-w-0 text-sm">
                  <span className="font-medium text-slate-800">{source.filename}</span>{' '}
                  <Badge tone={source.kind === 'records' ? 'sky' : 'indigo'}>{source.kind}</Badge>{' '}
                  {source.origin === 'sample' && <Badge tone="amber">SAMPLE</Badge>}
                  <p className="break-all font-mono text-xs text-slate-500">
                    {source.items} items · sha256 {source.content_hash.slice(0, 12)} · run{' '}
                    {source.run_id.slice(0, 8)}
                  </p>
                </div>
                <div className="flex gap-2">
                  <Button
                    variant="ghost"
                    aria-label={`Inspect ${source.filename}`}
                    onClick={() => run(async () => setInspected(await knowledge.getSource(source.source_id)))}
                  >
                    Inspect
                  </Button>
                  <Button
                    variant="danger"
                    aria-label={`Delete ${source.filename}`}
                    disabled={busy}
                    onClick={() => change(() => knowledge.deleteSource(source.source_id))}
                  >
                    Delete
                  </Button>
                </div>
              </li>
            ))}
          </ul>
        )}
        {inspected && (
          <CodeBlock
            label={`${inspected.filename}: stored ${inspected.kind === 'records' ? 'rows' : 'chunks'}`}
            code={inspected.content
              .map((item, i) => `#${i + 1}\n${typeof item === 'string' ? item : JSON.stringify(item)}`)
              .join('\n\n')}
          />
        )}
      </div>
    </Card>
  )
}

function Ontology({ ontology, onChange }) {
  const { busy, error, run } = useAction()
  const [name, setName] = useState('active')
  const [draft, setDraft] = useState(null)
  const [warnings, setWarnings] = useState([])
  const [rdf, setRdf] = useState(null)
  const stored = ontology?.[name] ?? ''
  const graph = ontology?.graph

  function save() {
    run(async () => {
      const result = await knowledge.saveOntology(name, draft ?? stored)
      setWarnings(result.warnings)
      setDraft(null)
      await onChange()
    })
  }

  return (
    <Card title="2. Ontology (CSL)" description="JSON-LD. The reference ontology is only used to measure coverage.">
      <div className="space-y-4">
        <Select
          label="Ontology"
          value={name}
          onChange={(e) => {
            setName(e.target.value)
            setDraft(null)
            setWarnings([])
            setRdf(null)
          }}
          options={[
            { value: 'active', label: 'Active' },
            { value: 'reference', label: 'Reference' },
          ]}
        />
        <TextArea
          label="JSON-LD"
          rows={10}
          mono
          value={draft ?? stored}
          onChange={(e) => setDraft(e.target.value)}
        />
        <Button onClick={save} loading={busy} disabled={!(draft ?? stored).trim()}>
          Validate and save
        </Button>{' '}
        <Button
          variant="secondary"
          disabled={!stored}
          onClick={() => run(async () => setRdf(await knowledge.getOntologyRdf(name)))}
        >
          Show as RDF
        </Button>
        <Failure error={error} />
        {warnings.length > 0 && (
          <Alert variant="warning">
            <BulletList items={warnings} />
          </Alert>
        )}

        {rdf && (
          <CodeBlock
            label={`Stored ${name} ontology: ${rdf.triples} RDF triples, ${rdf.classes} OWL classes`}
            code={rdf.turtle}
          />
        )}

        {ontology?.coverage && (
          <div>
            <h3 className="text-sm font-semibold text-slate-800">Coverage of the reference</h3>
            <p className="text-xs text-slate-500">
              Items found in both ÷ items in the reference, matched by label. Thresholds are example values.
            </p>
            <ul className="mt-2 space-y-1 text-sm text-slate-700">
              {ontology.coverage.map((m) => (
                <li key={m.metric}>
                  <Badge tone={m.passed ? 'emerald' : 'orange'}>{m.passed ? 'Pass' : 'Below'}</Badge>{' '}
                  {humanise(m.metric)}: {m.matched}/{m.expected} (threshold {Math.round(m.threshold * 100)}%)
                  {m.missing.length > 0 && <span className="text-slate-500"> · missing: {m.missing.join(', ')}</span>}
                </li>
              ))}
            </ul>
          </div>
        )}

        {graph && (
          <div>
            <p className="text-sm text-slate-700">
              Graph: {graph.nodes.length} entities, {graph.edges.length} relationships
            </p>
            <BulletList items={graph.problems} />
          </div>
        )}
      </div>
    </Card>
  )
}

function Evaluation({ result }) {
  const { busy, error, run } = useAction()
  const [evaluation, setEvaluation] = useState(null)
  const [expected, setExpected] = useState('')

  function evaluate(method) {
    run(async () =>
      setEvaluation(
        await knowledge.evaluateAnswer(
          result.question,
          result.answer,
          result.evidence.map((item) => item.text),
          expected,
          method,
        ),
      ),
    )
  }

  return (
    <Card
      title="Evaluate this answer"
      actions={
        <div className="flex gap-2">
          <Button variant="secondary" loading={busy} onClick={() => evaluate()}>
            Run checks
          </Button>
          <Button variant="ghost" disabled={busy} onClick={() => evaluate('deepeval')}>
            Score with DeepEval
          </Button>
        </div>
      }
    >
      <div className="mb-3">
        <TextArea
          label="Expected answer (optional)"
          hint="Write it yourself. It is needed to score contextual precision and recall."
          rows={3}
          maxLength={4000}
          value={expected}
          onChange={(e) => setExpected(e.target.value)}
        />
      </div>
      <Failure error={error} />
      {evaluation ? (
        <div className="space-y-2 text-sm text-slate-700">
          <p>
            Method: <strong>{evaluation.method === 'heuristic' ? 'word-overlap heuristic' : `${evaluation.method === 'deepeval' ? 'DeepEval' : 'model judge'} (${evaluation.model})`}</strong>
          </p>
          <ul className="space-y-1">
            {evaluation.metrics.map((m) => (
              <li key={m.metric}>
                <Badge tone={m.passed ? 'emerald' : 'red'}>{m.passed ? 'Pass' : 'Fail'}</Badge>{' '}
                {humanise(m.metric)}: {m.score} ({m.direction === 'min' ? 'at least' : 'at most'} {m.threshold})
              </li>
            ))}
          </ul>
          <p className="text-xs text-slate-500">
            {evaluation.explanation} {evaluation.threshold_note}
          </p>
          {evaluation.not_measured?.length > 0 && (
            <p className="text-xs text-slate-500">
              Not measured without an expected answer: {evaluation.not_measured.map(humanise).join(', ')}.
            </p>
          )}
          <BulletList items={evaluation.unsupported_claims} />
        </div>
      ) : (
        <p className="text-sm text-slate-500">Faithfulness, relevancy and hallucination, plus contextual precision and recall with an expected answer.</p>
      )}
    </Card>
  )
}

function Answer({ result }) {
  return (
    <>
      <Card title="Answer">
        <div className="space-y-3">
          <p className="flex flex-wrap items-center gap-2 text-sm text-slate-600">
            Paths that ran:
            {result.paths_run.length === 0
              ? ' none'
              : result.paths_run.map((path) => <Badge key={path} tone="indigo">{PATH_LABELS[path] ?? path}</Badge>)}
          </p>
          <p className="text-xs text-slate-500">
            Routing: {result.router}. Answer:{' '}
            {result.generation === 'llm' ? `written by ${result.model}` : result.generation === 'extractive' ? 'quoted evidence, no model' : 'no evidence, no model call'}.
          </p>
          {result.warnings.length > 0 && (
            <Alert variant="warning">
              <BulletList items={result.warnings} />
            </Alert>
          )}
          <ProseBlock text={result.answer} />
        </div>
      </Card>

      <Card title="Tool calls">
        <ol className="space-y-2 text-sm text-slate-700">
          {result.trace.length === 0 && <li>No tool was called.</li>}
          {result.trace.map((call, i) => (
            <li key={i}>
              <Badge tone={call.status === 'ok' ? 'emerald' : 'red'}>{call.status}</Badge>{' '}
              <code className="font-mono">{call.tool}</code> {JSON.stringify(call.input)}
              <details className="mt-1">
                <summary className="cursor-pointer text-xs text-slate-500">
                  Result ({call.new_evidence.length} new evidence)
                </summary>
                <ProseBlock text={call.result} />
              </details>
            </li>
          ))}
        </ol>
      </Card>

      <Card title={`Evidence (${result.evidence.length})`}>
        {result.evidence.length === 0 ? (
          <EmptyState title="Nothing was retrieved" />
        ) : (
          <ul className="space-y-3">
            {result.evidence.map((item) => (
              <li key={item.ref} className="rounded-lg border border-slate-200 p-3 text-sm">
                <p className="flex flex-wrap items-center gap-2">
                  <Badge tone={item.kind === 'entity' ? 'emerald' : 'slate'}>{item.ref}</Badge>
                  <span className="font-mono text-xs text-slate-500">
                    {item.id} · source {item.source_id} · run {item.run_id.slice(0, 8)}
                    {item.score !== undefined && ` · score ${item.score}`}
                  </span>
                </p>
                <ProseBlock text={item.text} />
              </li>
            ))}
          </ul>
        )}
      </Card>

      {result.graph && (
        <Card
          title="Graph retrieval"
          description={
            result.graph.queries.some((q) => q.cypher)
              ? 'Traversed in Neo4j with the Cypher shown below.'
              : 'An in-memory traversal. No Cypher is generated or run.'
          }
        >
          {result.graph.queries.some((q) => q.cypher) && (
            <CodeBlock
              label="Cypher that ran"
              code={result.graph.queries.flatMap((q) => q.cypher ?? []).join('\n\n')}
            />
          )}
          <CodeBlock label="Query details" code={JSON.stringify(result.graph.queries, null, 2)} />
          <h3 className="mb-1 mt-4 text-sm font-semibold text-slate-800">Relationships followed</h3>
          <BulletList
            items={result.graph.edges.map((e) => `${e.from} → ${e.relationship} → ${e.to}`)}
            empty={<p className="text-sm text-slate-500">None.</p>}
          />
        </Card>
      )}

      {result.evidence.length > 0 && <Evaluation result={result} />}
    </>
  )
}

export default function KnowledgeAgent() {
  const [config, setConfig] = useState(null)
  const [sources, setSources] = useState([])
  const [ontology, setOntology] = useState(null)
  const [loadError, setLoadError] = useState(null)
  const [question, setQuestion] = useState('')
  const [mode, setMode] = useState('agent')
  const [result, setResult] = useState(null)
  const asking = useAction()

  const refresh = useCallback(async () => {
    try {
      const [listed, stored] = await Promise.all([knowledge.listSources(), knowledge.getOntology()])
      setSources(listed.sources)
      setOntology(stored)
      setLoadError(null)
    } catch (caught) {
      setLoadError(caught)
    }
  }, [])

  useEffect(() => {
    refresh()
    knowledge.getKnowledgeConfig().then(setConfig).catch(setLoadError)
  }, [refresh])

  function ask(event) {
    event.preventDefault()
    setResult(null)
    asking.run(async () => setResult(await knowledge.askQuestion(question, mode)))
  }

  return (
    <div className="space-y-6">
      <header>
        <h1 className="text-xl font-semibold text-slate-900">Knowledge Agent</h1>
        <p className="mt-1 text-sm text-slate-500">
          Ask questions over your documents, records and ontology, and inspect what was retrieved.
        </p>
      </header>

      {config && !config.llm_configured && (
        <Alert variant="warning" title="Offline mode: no language model configured">
          Retrieval works. Routing uses keyword rules, answers quote the evidence, and evaluation is a
          word-overlap heuristic. In backend/.env set GROQ_API_KEY, or LLM_PROVIDER=ollama for a local
          model, then restart.
        </Alert>
      )}
      <Failure error={loadError} />

      <Sources sources={sources} onChange={refresh} />
      <Ontology ontology={ontology} onChange={refresh} />

      <Card title="3. Ask">
        <form onSubmit={ask} className="space-y-4">
          <TextInput
            label="Question"
            value={question}
            maxLength={500}
            onChange={(e) => setQuestion(e.target.value)}
          />
          <div className="flex flex-wrap gap-2">
            {EXAMPLES.map((example) => (
              <Button key={example} variant="secondary" className="px-3 py-1.5 text-xs" onClick={() => setQuestion(example)}>
                {example}
              </Button>
            ))}
          </div>
          <Select label="Retrieval mode" value={mode} onChange={(e) => setMode(e.target.value)} options={config?.crew_available ? [...MODES, CREW_MODE] : MODES} />
          <Button type="submit" loading={asking.busy} disabled={!question.trim()}>
            Ask
          </Button>
          <Failure error={asking.error} />
        </form>
      </Card>

      {result && <Answer result={result} />}
    </div>
  )
}
