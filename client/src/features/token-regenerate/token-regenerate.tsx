import { KeyRoundIcon, RotateCcwKeyIcon } from 'lucide-react'
import { useState } from 'react'
import { toast } from 'sonner'

import { useConfirmDialog } from '@/features/confirm/use-confirm-dialog'
import { Button } from '@/shared/components/ui/button'
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from '@/shared/components/ui/card'
import {
  Item,
  ItemActions,
  ItemContent,
  ItemMedia,
  ItemTitle,
} from '@/shared/components/ui/item'
import { parseApiError } from '@/shared/lib/utils'

type TokenRegenerateProps = {
  onSubmit: () => Promise<void>
}

export function TokenRegenerate(props: TokenRegenerateProps) {
  const { onSubmit } = props

  const confirmDialog = useConfirmDialog()
  const [pending, setPending] = useState(false)

  const handleChangeToken = async () => {
    if (pending) return
    await confirmDialog.confirm({
      title: 'Biztosan kérsz új kulcsot?',
      description:
        'Új kulcs létrehozása után az telepített alkalmazásokban az addon nem fog működni, amíg újra nem telepíted!',
      onConfirm: async () => {
        setPending(true)
        try {
          await onSubmit()
          toast.success('Új kulcs generálása elkészült.')
        } catch (error) {
          const message = parseApiError(error)
          toast.error(message)
          throw error
        } finally {
          setPending(false)
        }
      },
    })
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle>Kulcs kezelése</CardTitle>
        <CardDescription>
          A StremHU Source ennek a kulcsnak a segítségével azonosítja a
          felhasználót az alkalmazásokban.
        </CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-5">
        <Item variant="default" className="p-0">
          <ItemMedia variant="icon">
            <KeyRoundIcon />
          </ItemMedia>
          <ItemContent>
            <ItemTitle>Új kulcs kérése</ItemTitle>
          </ItemContent>
          <ItemActions onClick={handleChangeToken}>
            <Button
              size="icon-sm"
              variant="destructive"
              className="rounded-full"
              disabled={pending}
            >
              <RotateCcwKeyIcon />
            </Button>
          </ItemActions>
        </Item>
      </CardContent>
    </Card>
  )
}
