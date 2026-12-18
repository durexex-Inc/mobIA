import { fireEvent, render, screen, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import type { Imovel } from '@/lib/imoveis'
import { ID_DO_CODIGO_NO_CADASTRO } from './FormularioDeImovel'
import { ListaDeImoveis } from './ListaDeImoveis'

const refresh = vi.fn()
vi.mock('next/navigation', () => ({ useRouter: () => ({ refresh }) }))

function imovel(sobrescreve: Partial<Imovel> = {}): Imovel {
  return {
    id: 'i-1',
    codigo: 'AP-001',
    titulo: 'Apartamento no Centro',
    descricao: 'Dois quartos',
    tipo: 'APARTAMENTO',
    operacao: 'VENDA',
    status: 'DISPONIVEL',
    precoVenda: 35_000_000,
    precoAluguel: null,
    condominio: null,
    iptuMensal: null,
    bairro: 'Centro',
    cidade: 'Porto Alegre',
    uf: 'RS',
    zona: null,
    latitude: null,
    longitude: null,
    areaUtilM2: 70,
    quartos: 2,
    suites: 1,
    banheiros: 2,
    vagas: 1,
    caracteristicas: [],
    fotos: [],
    semFoto: false,
    atualizadoEm: '2026-09-28T12:00:00Z',
    ...sobrescreve,
  }
}

function linhaDe(texto: string) {
  const celula = screen.getByText(texto)
  const linha = celula.closest('tr')
  if (!linha) {
    throw new Error(`sem linha para ${texto}`)
  }
  return linha
}

describe('ListaDeImoveis (D6 do desenho)', () => {
  beforeEach(() => {
    HTMLDialogElement.prototype.showModal = function (this: HTMLDialogElement) {
      this.setAttribute('open', '')
    }
    HTMLDialogElement.prototype.close = function (this: HTMLDialogElement) {
      this.removeAttribute('open')
    }
    vi.stubGlobal('fetch', vi.fn(async () => new Response('{}')))
  })
  afterEach(() => vi.unstubAllGlobals())

  it('imovel retirado mostra o status "Inativo" por texto (cenario 3 do Gherkin)', () => {
    render(
      <ListaDeImoveis imoveis={[imovel({ codigo: 'AP-002', titulo: 'Casa retirada', status: 'INATIVO' })]} />,
    )

    const linha = linhaDe('Casa retirada')
    expect(within(linha).getByText('Inativo')).toBeInTheDocument()
  })

  it('imovel disponivel mostra o status "Disponível"', () => {
    render(<ListaDeImoveis imoveis={[imovel({ titulo: 'Apartamento disponível' })]} />)

    const linha = linhaDe('Apartamento disponível')
    expect(within(linha).getByText('Disponível')).toBeInTheDocument()
  })

  it('retirar so aparece na linha de imovel que nao esta INATIVO (D4: nao ha reativar)', () => {
    render(
      <ListaDeImoveis
        imoveis={[
          imovel({ id: 'i-disponivel', titulo: 'Disponível aqui', status: 'DISPONIVEL' }),
          imovel({ id: 'i-inativo', titulo: 'Retirado aqui', status: 'INATIVO' }),
        ]}
      />,
    )

    expect(
      within(linhaDe('Disponível aqui')).getByRole('button', { name: 'Retirar das buscas' }),
    ).toBeInTheDocument()
    expect(
      within(linhaDe('Retirado aqui')).queryByRole('button', { name: 'Retirar das buscas' }),
    ).toBeNull()
    // E nao ha controle de "Reativar" em lugar nenhum da tela.
    expect(screen.queryByRole('button', { name: /reativar/i })).toBeNull()
  })

  it('cada linha oferece editar, mesmo a retirada -- reativar e editar o Status', () => {
    render(<ListaDeImoveis imoveis={[imovel({ status: 'INATIVO', titulo: 'Retirado' })]} />)

    // Desde a TEC-400, "Editar" e um link para a pagina do imovel, nao um modal.
    expect(within(linhaDe('Retirado')).getByRole('link', { name: 'Editar' })).toHaveAttribute(
      'href',
      '/admin/imoveis/i-1',
    )
  })

  it('tem a coluna Foto antes de Código (TEC-405, D5)', () => {
    render(<ListaDeImoveis imoveis={[imovel()]} />)

    const cabecalhos = screen.getAllByRole('columnheader').map((c) => c.textContent)
    expect(cabecalhos.slice(0, 2)).toEqual(['Foto', 'Código'])
  })

  it('mostra o ícone de sem foto com texto para leitor de tela e title (CA-05)', () => {
    render(<ListaDeImoveis imoveis={[imovel({ semFoto: true })]} />)

    expect(screen.getByText('Imóvel sem foto')).toBeInTheDocument()
    expect(screen.getByTitle('Imóvel sem foto')).toBeInTheDocument()
  })

  it('não marca imóvel com foto', () => {
    render(<ListaDeImoveis imoveis={[imovel({ semFoto: false })]} />)

    expect(screen.queryByText('Imóvel sem foto')).toBeNull()
  })

  it.each(['DISPONIVEL', 'RESERVADO', 'VENDIDO', 'ALUGADO', 'INATIVO'] as const)(
    'marca sem foto em %s (CA-04)',
    (status) => {
      render(<ListaDeImoveis imoveis={[imovel({ status, semFoto: true })]} />)

      expect(screen.getByText('Imóvel sem foto')).toBeInTheDocument()
    },
  )

  it('lista vazia mostra o estado vazio, e o botao leva o foco ao "Codigo" do cadastro (TEC-398, D5)', () => {
    render(
      <>
        <input id={ID_DO_CODIGO_NO_CADASTRO} aria-label="Código" />
        <ListaDeImoveis imoveis={[]} />
      </>,
    )

    expect(screen.getByText('Nenhum imóvel cadastrado.')).toBeInTheDocument()
    expect(screen.queryByRole('table')).toBeNull()

    fireEvent.click(screen.getByRole('button', { name: 'Cadastrar primeiro imóvel' }))

    expect(screen.getByLabelText('Código')).toHaveFocus()
  })
})
