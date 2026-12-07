# Usado pelo compilar.bat: lê VERSAO e AUTOR do PainelSam.py e preenche o modelo versao.txt.
import ast
import os
import sys

aqui = os.path.dirname(os.path.abspath(__file__))
valores = {}
with open(os.path.join(aqui, 'PainelSam.py'), encoding='utf-8') as f:
    for no in ast.parse(f.read()).body:
        if isinstance(no, ast.Assign) and len(no.targets) == 1 and getattr(no.targets[0], 'id', '') in ('VERSAO', 'AUTOR'):
            valores[no.targets[0].id] = ast.literal_eval(no.value)
partes = [int(x) for x in valores['VERSAO'].split('.')]
partes = (partes + [0, 0, 0, 0])[:4]
with open(os.path.join(aqui, 'versao.txt'), encoding='utf-8') as f:
    modelo = f.read()
saida = (modelo.replace('{VERSAO_TUPLA}', ', '.join(map(str, partes)))
               .replace('{VERSAO4}', '.'.join(map(str, partes)))
               .replace('{AUTOR}', valores['AUTOR']))
with open(sys.argv[1], 'w', encoding='utf-8') as f:
    f.write(saida)
print(f'Versão {valores["VERSAO"]}')
