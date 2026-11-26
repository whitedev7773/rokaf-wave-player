# ROKAF Wave Player

`index.html`을 브라우저에서 열면 Wave Player를 사용할 수 있습니다.

## MIDI·MuseScore 악보 변환

이 저장소에는 [MIDI to Sequence DSL 0.8.1](midi-to-seq-dsl/skills/midi-to-seq-dsl/README.md) 소스가 포함되어 있습니다. 변환기는 드럼을 포함한 모든 트랙의 재생 정보를 Wave Player 악보로 변환합니다.

저장소 루트에서 아래 명령을 실행합니다. Python 3.10 이상이 필요하며, `--player`로 재생 타이밍을 검증하려면 Node.js도 필요합니다. `.mscz`를 입력할 때는 호환되는 MuseScore가 필요합니다.

```sh
python -m pip install -r midi-to-seq-dsl/skills/midi-to-seq-dsl/requirements.txt
python midi-to-seq-dsl/skills/midi-to-seq-dsl/scripts/generate.py input.mid -o output.txt --player index.html --use-defaults
```

생성한 `output.txt`는 Wave Player의 **Load**로 열 수 있습니다. 편집기의 15개 Seq 한도를 넘는 변환 결과는 스킬 안내에서 트랙 선택 방법을 확인하세요. [스킬 안내](midi-to-seq-dsl/skills/midi-to-seq-dsl/SKILL.md)

## 테스트

```sh
node --test playback.test.cjs
python -m unittest discover -s midi-to-seq-dsl/skills/midi-to-seq-dsl/tests
```
