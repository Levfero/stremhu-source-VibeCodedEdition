import { createFileRoute, redirect, useNavigate } from '@tanstack/react-router'
import { useEffect } from 'react'
import { toast } from 'sonner'

import {
  Item,
  ItemContent,
  ItemMedia,
  ItemTitle,
} from '@/shared/components/ui/item'
import { Spinner } from '@/shared/components/ui/spinner'
import { parseApiError } from '@/shared/lib/utils'
import { useLogout } from '@/shared/queries/auth'
import { getMe } from '@/shared/queries/me'

export const Route = createFileRoute('/logout')({
  beforeLoad: async ({ context }) => {
    const queryClient = context.queryClient

    const me = await queryClient.ensureQueryData(getMe())

    if (me === null) {
      throw redirect({ to: '/login' })
    }
  },
  component: LogoutRoute,
})

function LogoutRoute() {
  const navigate = useNavigate()
  const { mutateAsync: logout } = useLogout()

  useEffect(() => {
    let active = true
    let timer: ReturnType<typeof setTimeout> | undefined

    const handleLogout = async () => {
      try {
        await logout()
        if (!active) return
        timer = setTimeout(() => {
          navigate({ to: '/login' })
        }, 1000)
      } catch (error) {
        if (!active) return
        // A munkamenet még él: hibaüzenettel visszavisszük a felhasználót a kezdőoldalra.
        toast.error(parseApiError(error))
        navigate({ to: '/', replace: true })
      }
    }

    handleLogout()

    return () => {
      active = false
      clearTimeout(timer)
    }
  }, [])

  return (
    <div className="flex justify-center py-4">
      <Item variant="muted" className="rounded-4xl">
        <ItemMedia>
          <Spinner />
        </ItemMedia>
        <ItemContent>
          <ItemTitle className="line-clamp-1 pr-2">Kijelentkezés...</ItemTitle>
        </ItemContent>
      </Item>
    </div>
  )
}
